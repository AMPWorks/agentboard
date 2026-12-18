# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Peer sync between the user's own Macs: identity, config, pairing, export, merge.

Each install has a random machine id (`machine.json`) and an ed25519 key
pair used for nothing but AgentBoard (`peer-keys/`). Pairing exchanges a
code that holds only public data; adding one pins the peer's ssh host key
(`peer-keys/known_hosts`, under `HostKeyAlias=agentboard-<id>`), authorizes
the peer's key in `~/.ssh/authorized_keys` behind a forced command
(`agentboard peer-gate <id>`), and writes the peer to `config.json`.

`peer-sync` (peer_sync.py) pulls each peer's export over ssh into
`peers/<id>.json`; `build_snapshot` merges those files with `merge_into`,
reading local files only. The export (`build_export`) holds this Mac's own
sessions only, filtered by `peer_share`, so nothing is relayed or loops.

Post-quantum keys: where /usr/bin/ssh has the `ssh-mldsa44-ed25519` type,
each Mac also makes a client key of that type and sends it, with its ssh
host key of that type, in the pairing code and in every export line. A Mac
that receives them over a connection it opened stores them as pending
(`accept_pq_keys`), keeps the Ed25519 ones working until the new ones are
seen to work (`confirm_pq_login`, `confirm_pq_host`), then drops those.
`inbound_keys` and `pinned_host_keys` are the only places that decide which
keys count; `reconcile_trust` makes authorized_keys and known_hosts agree.
"""

import base64
import binascii
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import socket
import struct
import subprocess
import tempfile
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db
from . import diag

PROTOCOL_VERSION = 1
MACHINE_FILE = "machine.json"
KEYS_DIR = "peer-keys"
KEY_FILE = "id_ed25519"
KNOWN_HOSTS_FILE = "known_hosts"
PEERS_DIR = "peers"
STAMP_FILE = "peers.stamp"
LOCK_FILE = "peer-sync.lock"

AUTH_MARKER = "agentboard-peer:"
CODE_PREFIX = "agentboard-pair:"
MAX_CODE_CHARS = 8192  # a code with both post-quantum keys is about 5,500
HOST_KEY_PATH = Path("/etc/ssh/ssh_host_ed25519_key.pub")

# The only key exchange a connection to a paired Mac may use (peer_cli.ssh_argv):
# hybrid post-quantum, so recorded traffic can't be decrypted later. An exact
# name, never `+`/`^`: a Mac that can't do it is refused, not downgraded.
PQ_KEX = "mlkem768x25519-sha256"

# The final hybrid signature key type (OpenSSH 10.6). 10.4 and 10.5 have an
# incompatible experimental form under the @openssh.com name, so every check
# is on this exact name, never on a version or on ssh-keygen succeeding.
PQ_KEY_TYPE = "ssh-mldsa44-ed25519"
PQ_KEYGEN_TYPE = "mldsa44-ed25519"
PQ_EXPERIMENTAL_TYPE = PQ_KEY_TYPE + "@openssh.com"
PQ_KEY_FILE = "id_mldsa44_ed25519"
PQ_HOST_KEY_PATH = Path("/etc/ssh/ssh_host_mldsa44_ed25519_key.pub")
PQ_BLOB_LEN = 1371   # string type (4+19), string key (4+1344)

# The system tools by path: another OpenSSH on PATH may know other key types
# than the ssh and sshd that use these keys.
SSH_BIN = "/usr/bin/ssh"
SSH_KEYGEN_BIN = "/usr/bin/ssh-keygen"
SSH_KEYSCAN_BIN = "/usr/bin/ssh-keyscan"
SSHD_BIN = "/usr/sbin/sshd"

SHARE_LEVELS = ("full", "titles", "state")
DEFAULT_SHARE = "full"
DEFAULT_STALE_DAYS = 7
# No line (export or heartbeat) for this long: the peer is offline and its
# sessions are shown stale. The serving side sends a heartbeat every 15 s.
OFFLINE_AFTER_SECS = 45
HEARTBEAT_SECS = 15

COMMAND_TIMEOUT_SECS = 5
REMOTE_LOGIN_PORT = 22

# Exit code of focus/resume/mark --machine when the peer is offline or
# unknown, distinct from focus's 1/4/5.
EXIT_PEER_UNAVAILABLE = 6

# Every pattern is anchored with \A and \Z, never ^ and $: `$` also matches
# before a trailing newline, which would let "value\n" through.
_UUID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_USER_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9._-]{0,63}\Z")
# First character alphanumeric, so a host can never read as an ssh option.
_HOST_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.:%_-]{0,252}\Z")
_ED25519_PREFIX = "AAAAC3NzaC1lZDI1NTE5"
_KEY_RE = re.compile(r"\Assh-ed25519 (" + _ED25519_PREFIX + r"[A-Za-z0-9+/]{1,200}={0,2})\Z")
_PQ_KEY_RE = re.compile(r"\A" + PQ_KEY_TYPE + r" ([A-Za-z0-9+/]{%d})\Z" % (PQ_BLOB_LEN * 4 // 3))
_PQ_BLOB_HEAD = (struct.pack(">I", len(PQ_KEY_TYPE)) + PQ_KEY_TYPE.encode()
                 + struct.pack(">I", PQ_BLOB_LEN - 8 - len(PQ_KEY_TYPE)))
MAX_NAME_CHARS = 64


class PeerError(Exception):
    """A user-facing failure (bad code, unknown peer, malformed config)."""


class MalformedConfigError(PeerError):
    pass


# -- small helpers ----------------------------------------------------------------

def _home(home=None) -> Path:
    return Path(home) if home is not None else db.home_dir()


def now_iso(now=None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_ts(value):
    # ASCII only: fromisoformat takes any character as the date/time
    # separator, a lone surrogate included, which the app can't decode.
    if not isinstance(value, str) or not value or not value.isascii():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _atomic_write(path: Path, data: bytes, mode=0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def clean_name(value) -> str | None:
    """A display name: a string of 1..64 printable characters, else None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_NAME_CHARS:
        return None
    if any(unicodedata.category(ch)[0] == "C" for ch in value):
        return None
    return value


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value))


def valid_host(value) -> bool:
    return isinstance(value, str) and bool(_HOST_RE.match(value))


def same_host(a, b) -> bool:
    """True when two addresses name the same host: DNS names ignore case and
    a trailing dot (the `.local` name keeps LocalHostName's case)."""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    return a.rstrip(".").lower() == b.rstrip(".").lower()


def valid_user(value) -> bool:
    return isinstance(value, str) and bool(_USER_RE.match(value))


def valid_key(value) -> bool:
    if not isinstance(value, str):
        return False
    match = _KEY_RE.match(value)
    if not match:
        return False
    try:
        blob = base64.b64decode(match.group(1), validate=True)
    except (binascii.Error, ValueError):
        return False
    # string "ssh-ed25519" (4+11) + string key (4+32)
    return len(blob) == 51


def valid_pq_key(value) -> bool:
    """`ssh-mldsa44-ed25519 <base64>` whose blob is that type name and one
    key string of the right length, and nothing else."""
    if not isinstance(value, str):
        return False
    match = _PQ_KEY_RE.match(value)
    if not match:
        return False
    try:
        blob = base64.b64decode(match.group(1), validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(blob) == PQ_BLOB_LEN and blob.startswith(_PQ_BLOB_HEAD)


def key_fingerprint(key) -> str | None:
    """`SHA256:...` as `ssh-keygen -l` prints it, for a key that passes
    valid_key or valid_pq_key; None for anything else."""
    if not (valid_key(key) or valid_pq_key(key)):
        return None
    digest = hashlib.sha256(base64.b64decode(key.split(" ")[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def _run(run, argv, timeout=COMMAND_TIMEOUT_SECS):
    try:
        return run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


_DEFAULT_RUN = subprocess.run
_pq_capable_cache = {}


def pq_capable(run=_DEFAULT_RUN) -> bool | None:
    """Whether this Mac's ssh has the final post-quantum key type; None when
    that can't be told (a timeout, a failure). A caller must not change any
    trust on None. A True or False is kept for the life of the process."""
    if run is _DEFAULT_RUN and "value" in _pq_capable_cache:
        return _pq_capable_cache["value"]
    result = _run(run, [SSH_BIN, "-Q", "key"])
    names = (getattr(result, "stdout", None) or "").split()
    if result is None or getattr(result, "returncode", 1) != 0 or not names:
        return None
    value = PQ_KEY_TYPE in names
    if run is _DEFAULT_RUN:
        _pq_capable_cache["value"] = value
    return value


def inbound_capable(run=_DEFAULT_RUN) -> bool | None:
    """Whether a paired Mac can log in to this one with a post-quantum key:
    pq_capable(), and sshd's own settings don't leave the type out. Not
    cached, since sshd_config can change."""
    capable = pq_capable(run)
    if capable is not True:
        return capable
    result = _run(run, [SSHD_BIN, "-G"])
    if result is not None and getattr(result, "returncode", 1) == 0:
        for line in (result.stdout or "").splitlines():
            name, _, value = line.strip().partition(" ")
            if name.lower() == "pubkeyacceptedalgorithms":
                return PQ_KEY_TYPE in value.strip().split(",")
    # Stock settings accept the type.
    diag.warn("peers", "sshd_config_unread")
    return True


def _scutil(run, key):
    result = _run(run, ["/usr/sbin/scutil", "--get", key], timeout=2)
    if result is None or getattr(result, "returncode", 1) != 0:
        return None
    return (result.stdout or "").strip() or None


# -- identity ---------------------------------------------------------------------

def read_machine(home=None) -> dict | None:
    """This Mac's {id, name} from machine.json, or None (never creates it)."""
    path = _home(home) / MACHINE_FILE
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not valid_id(data.get("id")):
        return None
    return {"id": data["id"], "name": clean_name(data.get("name")) or "Mac"}


def default_machine_name(run=subprocess.run) -> str:
    name = clean_name(_scutil(run, "ComputerName"))
    if name:
        return name
    node = (platform.node() or "").split(".")[0]
    return clean_name(node) or "Mac"


def ensure_machine(home=None, run=subprocess.run) -> dict:
    """machine.json's identity, created on first use with a random id."""
    existing = read_machine(home)
    if existing:
        return existing
    machine = {"id": str(uuid.uuid4()), "name": default_machine_name(run)}
    _atomic_write(_home(home) / MACHINE_FILE, (json.dumps(machine, indent=2) + "\n").encode(), 0o644)
    diag.info("peers", "machine_created", id=machine["id"])
    return machine


def set_machine_name(name, home=None, run=subprocess.run) -> dict:
    clean = clean_name(name)
    if not clean:
        raise PeerError(f"invalid machine name: {name!r}")
    machine = ensure_machine(home, run)
    machine["name"] = clean
    _atomic_write(_home(home) / MACHINE_FILE, (json.dumps(machine, indent=2) + "\n").encode(), 0o644)
    return machine


def keys_dir(home=None) -> Path:
    return _home(home) / KEYS_DIR


def key_path(home=None) -> Path:
    return keys_dir(home) / KEY_FILE


def known_hosts_path(home=None) -> Path:
    return keys_dir(home) / KNOWN_HOSTS_FILE


def ensure_keypair(home=None, run=subprocess.run) -> str:
    """AgentBoard's own ed25519 public key, generating the pair on first use
    (ssh-keygen; both files 0600 in a 0700 directory)."""
    private = key_path(home)
    public = private.with_suffix(".pub")
    if not (private.is_file() and public.is_file()):
        directory = keys_dir(home)
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        for path in (private, public):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        machine = ensure_machine(home, run)
        result = _run(run, [SSH_KEYGEN_BIN, "-q", "-t", "ed25519", "-N", "",
                            "-C", f"agentboard-{machine['id']}", "-f", str(private)], timeout=20)
        if result is None or getattr(result, "returncode", 1) != 0 or not public.is_file():
            raise PeerError("couldn't generate AgentBoard's ssh key (ssh-keygen failed)")
        diag.info("peers", "key_created")
    for path in (private, public):
        os.chmod(path, 0o600)
    key = " ".join(public.read_text().split()[:2])
    if not valid_key(key):
        raise PeerError(f"{public} does not hold an ed25519 public key")
    return key


def read_host_key(path=HOST_KEY_PATH) -> str | None:
    try:
        parts = Path(path).read_text().split()
    except OSError:
        return None
    key = " ".join(parts[:2])
    return key if valid_key(key) else None


def pq_key_path(home=None) -> Path:
    return keys_dir(home) / PQ_KEY_FILE


def _read_public(path) -> tuple:
    """(the first two words, the first word) of a .pub file; (None, None)
    when it can't be read."""
    try:
        parts = Path(path).read_text().split()
    except (OSError, ValueError):
        return None, None
    return " ".join(parts[:2]), (parts[0] if parts else "")


def own_pq_key(home=None) -> str | None:
    """This Mac's post-quantum client public key when the pair is there in
    the final format. Never creates one."""
    private = pq_key_path(home)
    key, _ = _read_public(private.with_suffix(".pub"))
    return key if valid_pq_key(key) and private.is_file() else None


def _derived_pq_key(private, run) -> tuple:
    """(public key, ran): what the private file really signs as. `ran` is
    False when ssh-keygen gave no answer at all (a timeout)."""
    result = _run(run, [SSH_KEYGEN_BIN, "-y", "-P", "", "-f", str(private)])
    if result is None:
        return None, False
    key = " ".join((getattr(result, "stdout", None) or "").split()[:2])
    return (key if getattr(result, "returncode", 1) == 0 and valid_pq_key(key) else None), True


# Pairs this process has checked with _derived_pq_key, by the stat of both files.
_verified_pq_pairs = set()


def _pq_pair_stamp(private):
    stamp = [str(private)]
    for path in (private, private.with_suffix(".pub")):
        st = path.stat()
        stamp += [st.st_ino, st.st_mtime_ns, st.st_size]
    return tuple(stamp)


def ensure_pq_keypair(home=None, run=subprocess.run) -> str | None:
    """This Mac's post-quantum client public key, creating the pair on first
    use; None when ssh lacks the type or anything fails (the Ed25519 key and
    pairing keep working). A private key that works is never replaced: a
    .pub that is missing or doesn't belong to it is rewritten from it."""
    if pq_capable(run) is not True:
        return None
    directory, private = keys_dir(home), pq_key_path(home)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        # One creator at a time, and the state is read under the lock, so
        # two processes never each make a pair.
        with _locked_dir(directory):
            return _ensure_pq_locked(private, home, run)
    except (OSError, PeerError) as exc:
        diag.warn("peers", "pq_key_failed", exc=type(exc).__name__)
        return None


def _ensure_pq_locked(private, home, run):
    public = private.with_suffix(".pub")
    existing = own_pq_key(home)
    if existing and _pq_pair_stamp(private) in _verified_pq_pairs:
        return existing
    if private.is_file():
        derived, ran = _derived_pq_key(private, run)
        if derived is None and (existing or not ran):
            diag.warn("peers", "pq_key_failed", reason="unreadable private key")
            return None
        if derived is not None:
            if derived != existing:
                _atomic_write(public, (derived + "\n").encode())
                diag.info("peers", "pq_key_repaired")
            _verified_pq_pairs.add(_pq_pair_stamp(private))
            return derived
    # Missing, or left in the experimental format, which no ssh reads now.
    machine = ensure_machine(home, run)
    work = Path(tempfile.mkdtemp(prefix=f".{PQ_KEY_FILE}.", dir=str(private.parent)))
    try:
        new = work / PQ_KEY_FILE
        result = _run(run, [SSH_KEYGEN_BIN, "-q", "-t", PQ_KEYGEN_TYPE, "-N", "",
                            "-C", f"agentboard-{machine['id']}", "-f", str(new)], timeout=20)
        key, _ = _read_public(new.with_suffix(".pub"))
        if result is None or getattr(result, "returncode", 1) != 0 or not valid_pq_key(key) \
                or not new.is_file():
            diag.warn("peers", "pq_key_failed", reason="ssh-keygen")
            return None
        derived, _ran = _derived_pq_key(new, run)
        if derived != key:
            diag.warn("peers", "pq_key_failed", reason="the new pair does not match")
            return None
        for path in (new, new.with_suffix(".pub")):
            os.chmod(path, 0o600)
        # Private first, .pub last: a valid .pub always has its private key.
        os.replace(new, private)
        os.replace(new.with_suffix(".pub"), public)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _verified_pq_pairs.add(_pq_pair_stamp(private))
    diag.info("peers", "pq_key_created", fingerprint=key_fingerprint(key))
    return key


def read_pq_host_key(path=None, run=subprocess.run, connect=None) -> tuple:
    """(this Mac's post-quantum ssh host key or None, state). The key is
    returned only in state `ok`: a paired Mac that pinned a key sshd doesn't
    serve could never connect. The others: `missing`, `experimental` (the
    file is in the format OpenSSH 10.4 and 10.5 wrote), `invalid`,
    `not_served`, and `unknown` (couldn't be checked)."""
    path = Path(path if path is not None else PQ_HOST_KEY_PATH)
    if not path.exists():
        return None, "missing"
    key, word = _read_public(path)
    if word == PQ_EXPERIMENTAL_TYPE:
        return None, "experimental"
    if not valid_pq_key(key):
        return None, "invalid"
    if pq_capable(run) is not True:
        return None, "unknown"
    state = _pq_host_key_served(key, run, connect)
    return (key if state == "ok" else None), state


def _pq_host_key_served(key, run=subprocess.run, connect=None) -> str:
    """ok | not_served | unknown: whether the sshd answering on loopback
    serves `key`. With Remote Login off there is nothing to ask, and the
    file is trusted as the Ed25519 one is."""
    login = remote_login_status(connect) if connect else remote_login_status()
    if login == "off":
        return "ok"
    if login != "on":
        return "unknown"
    result = _run(run, [SSH_KEYSCAN_BIN, "-T", "2", "-t", f"ed25519,{PQ_KEYGEN_TYPE}", "127.0.0.1"],
                  timeout=2 * COMMAND_TIMEOUT_SECS)
    if result is None:
        return "unknown"
    banners, ed25519, found = 0, False, set()
    for line in (result.stdout or "").splitlines():
        if line.startswith("# "):
            banners += " SSH-" in line
            continue
        offered = " ".join(line.split()[1:3])
        ed25519 = ed25519 or valid_key(offered)
        if valid_pq_key(offered):
            found.add(offered)
    if found:
        return "ok" if key in found else "not_served"
    # keyscan opens one connection per type and prints one `# host SSH-...`
    # line for each that answered. Only a scan where both did, with nothing
    # on stderr, says that sshd has no key of this type.
    if (ed25519 and getattr(result, "returncode", 1) == 0 and banners == 2
            and not (result.stderr or "").strip()):
        return "not_served"
    return "unknown"


def own_pq_keys(home=None, run=subprocess.run, connect=None) -> dict:
    """What this Mac offers the others: {capable, key, host_key,
    host_key_state}. Never creates a key. Both keys are None where ssh lacks
    the type (a Mac that can't use them must not send them)."""
    capable = pq_capable(run)
    host_key, state = read_pq_host_key(run=run, connect=connect)
    return {"capable": capable, "key": own_pq_key(home) if capable else None,
            "host_key": host_key, "host_key_state": state}


def login_name() -> str:
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name


def suggested_host(run=subprocess.run) -> str:
    """The `.local` name (peer_address.local_name)."""
    from . import peer_address
    return peer_address.local_name(run)


# -- config -----------------------------------------------------------------------

def config_file(home=None) -> Path:
    return _home(home) / "config.json"


def load_config(home=None) -> dict:
    path = config_file(home)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def update_config(mutate, home=None) -> dict:
    """Read config.json, apply `mutate(dict)` and write it back atomically,
    keeping every other key. A file that is not a JSON object is refused
    (MalformedConfigError) rather than overwritten. The read-modify-write
    holds a lock on the data directory, so two changes at once (Settings,
    a CLI call) never lose one."""
    path = config_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked_dir(path.parent):
        return _update_config_locked(path, mutate)


def _update_config_locked(path, mutate) -> dict:
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise MalformedConfigError(f"{path} is not valid JSON ({exc}); fix or remove it first")
        if not isinstance(data, dict):
            raise MalformedConfigError(f"{path} is not a JSON object; fix or remove it first")
    mode = 0o644
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    mutate(data)
    _atomic_write(path, (json.dumps(data, indent=2) + "\n").encode(), mode)
    return data


def advertised_address(config, run=subprocess.run, candidates=None) -> dict:
    """The address this Mac's pairing code and export carry, as
    {address, source, kind}: config.json's `peer_address` when it is a
    valid host (no detection runs then), else the automatic choice from
    `candidates` (detected when not given)."""
    value = config.get("peer_address")
    if value is not None:
        if valid_host(value):
            return {"address": value, "source": "config", "kind": "custom"}
        diag.debug("peers", "peer_address_invalid", value=str(value)[:80])
    from . import peer_address
    if candidates is None:
        candidates = peer_address.candidates(run)
    return {**peer_address.automatic(candidates), "source": "auto"}


def set_address(value, home=None) -> None:
    """Save the address other Macs reach this one at (`peer_address`);
    None goes back to choosing it automatically."""
    if value is not None:
        value = value.strip() if isinstance(value, str) else value
        if not valid_host(value):
            raise PeerError(f"invalid address: {value!r} (use a host name or IP address, "
                            "starting with a letter or digit)")

    def mutate(data):
        if value is None:
            data.pop("peer_address", None)
        else:
            data["peer_address"] = value

    update_config(mutate, home)
    touch_stamp(home)


def share_level(config) -> str:
    value = config.get("peer_share")
    return value if value in SHARE_LEVELS else DEFAULT_SHARE


def stale_days(config) -> int:
    value = config.get("peer_stale_days")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return DEFAULT_STALE_DAYS


# The two post-quantum keys of a paired Mac in its config.json entry. Each
# has three companions: `<x>_pending` (learned over sync and not seen to work
# yet), `<x>_source` (`code` or `sync`) and `<x>_at` (when it became the only
# one trusted).
_PQ_FIELDS = (("pq_public_key", "pq_key"), ("pq_host_key", "pq_host"))
_PQ_ENTRY_FIELDS = (("pq_public_key", "pq_key_pending", "pq_key_source", "pq_key_at"),
                    ("pq_host_key", "pq_host_pending", "pq_host_source", "pq_host_at"))
# What the sync line, the cache and the log call the two.
_PQ_NAMES = {"pq_public_key": "key", "pq_host_key": "host_key"}


def _clean_pq(entry) -> dict:
    out = {}
    for field, pending, source, at in _PQ_ENTRY_FIELDS:
        key = entry.get(field) if valid_pq_key(entry.get(field)) else None
        out[field] = key
        out[pending] = key is not None and entry.get(pending) is True
        out[source] = entry.get(source) if key and entry.get(source) in ("code", "sync") else None
        out[at] = entry.get(at) if key and parse_ts(entry.get(at)) is not None else None
    return out


def _clean_peer(entry) -> dict | None:
    if not isinstance(entry, dict):
        return None
    peer_id, host, user = entry.get("id"), entry.get("host"), entry.get("user")
    if not (valid_id(peer_id) and valid_host(host) and valid_user(user)):
        return None
    public_key = entry.get("public_key")
    host_key = entry.get("host_key")
    return {
        "id": peer_id,
        "name": clean_name(entry.get("name")) or host,
        "host": host,
        "user": user,
        # Missing means on (the default); anything but true otherwise is off,
        # so a hand-edited "off" or 0 never allows opening.
        "allow_open": entry.get("allow_open", True) is True,
        "public_key": public_key if valid_key(public_key) else None,
        "host_key": host_key if valid_key(host_key) else None,
        **_clean_pq(entry),
        "fingerprint": fp if isinstance(fp := entry.get("fingerprint"), str)
        and _FINGERPRINT_RE.match(fp) else None,
        "dismissed_address": dismissed if valid_host(dismissed := entry.get("dismissed_address"))
        else None,
        # The name this Mac shows for it, set here only; sync never changes it.
        "alias": clean_name(entry.get("alias")),
    }


def configured_peers(config) -> list:
    """The valid entries of config.json's `peers`, in order; invalid ones and
    repeated ids are skipped."""
    raw = config.get("peers")
    if not isinstance(raw, list):
        return []
    peers, seen = [], set()
    for entry in raw:
        peer = _clean_peer(entry)
        if peer and peer["id"] not in seen:
            seen.add(peer["id"])
            peers.append(peer)
    return peers


def find_peer(config, peer_id) -> dict | None:
    return next((p for p in configured_peers(config) if p["id"] == peer_id), None)


def own_name(peer, cache) -> str:
    """The name a paired Mac gives itself: the one its last synced line
    carried (its cache's `machine.name`), else the name saved at pairing."""
    machine = (cache or {}).get("machine")
    cached = clean_name(machine.get("name")) if isinstance(machine, dict) else None
    return cached or peer["name"]


def display_name(peer, cache) -> str:
    """The name this board shows for a paired Mac: its alias when one is set
    here, else its own name (`own_name`)."""
    return peer.get("alias") or own_name(peer, cache)


# -- pairing code -----------------------------------------------------------------

FINGERPRINT_GROUPS = 6
_FINGERPRINT_RE = re.compile(r"\A[0-9A-F]{4}(-[0-9A-F]{4}){%d}\Z" % (FINGERPRINT_GROUPS - 1))
_CODE_FIELDS = ("id", "name", "user", "host", "key", "host_key")
# A code with post-quantum keys is version 2. A Mac without any still makes
# version 1, which every AgentBoard reads.
CODE_VERSION_PQ = 2
_CODE_PQ_FIELDS = ("pq_key", "pq_host_key")


def fingerprint(payload) -> str:
    """96 bits (six groups of four hex digits) of SHA-256 over every field of
    a pairing code's payload, so no part of the code (host and login name
    included) can change without the fingerprint changing."""
    fields = _CODE_FIELDS
    if payload.get("v") == CODE_VERSION_PQ:
        fields += ("v", *_CODE_PQ_FIELDS)
    canonical = json.dumps({k: payload.get(k) for k in fields}, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(canonical.encode()).hexdigest().upper()
    return "-".join(digest[i:i + 4] for i in range(0, 4 * FINGERPRINT_GROUPS, 4))


PROBE_ERROR = "couldn't check this Mac's OpenSSH; try again"


def build_code(home=None, run=subprocess.run, host_key_path=HOST_KEY_PATH, address=None,
               own=None) -> dict:
    """This Mac's pairing code and the parts shown next to it. Its host is
    `address`, else advertised_address()'s; its post-quantum keys are `own`'s
    (own_pq_keys(), read here when not given)."""
    if address is not None and not valid_host(address):
        raise PeerError(f"invalid address: {address!r}")
    machine = ensure_machine(home, run)
    public_key = ensure_keypair(home, run)
    host_key = read_host_key(host_key_path)
    if host_key is None:
        raise PeerError(f"couldn't read this Mac's ssh host key ({host_key_path}); "
                        "turn on Remote Login first")
    ensure_pq_keypair(home, run)
    if own is None:
        own = own_pq_keys(home, run)
    # Never a code that leaves out a key this Mac has: pairing again with it
    # would take that key away on the other Mac.
    if own["capable"] is None and own_pq_key(home):
        raise PeerError(PROBE_ERROR)
    if own["capable"] and own["host_key_state"] == "unknown":
        raise PeerError("couldn't check this Mac's ssh host key; try again")
    payload = {
        "v": PROTOCOL_VERSION,
        "id": machine["id"],
        "name": machine["name"],
        "user": login_name(),
        "host": address or advertised_address(load_config(home), run)["address"],
        "key": public_key,
        "host_key": host_key,
    }
    extra = {k: v for k, v in (("pq_key", own["key"]), ("pq_host_key", own["host_key"])) if v}
    if extra:
        payload.update(extra, v=CODE_VERSION_PQ)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    code = CODE_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return {"code": code, "fingerprint": fingerprint(payload),
            **{k: payload[k] for k in ("id", "name", "user", "host")}}


def parse_code(code) -> dict:
    """The validated payload of a pairing code; PeerError on anything off."""
    if not isinstance(code, str):
        raise PeerError("the pairing code is not text")
    code = "".join(code.split())
    if len(code) > MAX_CODE_CHARS:
        raise PeerError("the pairing code is too long")
    if not code.startswith(CODE_PREFIX):
        raise PeerError("this is not an AgentBoard pairing code")
    body = code[len(CODE_PREFIX):]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        payload = json.loads(raw.decode())
    except (binascii.Error, ValueError, UnicodeDecodeError, RecursionError):
        raise PeerError("the pairing code is damaged (copy all of it)")
    if not isinstance(payload, dict):
        raise PeerError("the pairing code is damaged (copy all of it)")
    version = payload.get("v")
    if type(version) is not int or version not in (PROTOCOL_VERSION, CODE_VERSION_PQ):
        raise PeerError("the pairing code is from an incompatible AgentBoard version")
    expected = {"v", *_CODE_FIELDS}
    extra = set(payload) & set(_CODE_PQ_FIELDS) if version == CODE_VERSION_PQ else set()
    if set(payload) != expected | extra or (version == CODE_VERSION_PQ and not extra):
        raise PeerError("the pairing code has unexpected fields")
    name = clean_name(payload["name"])
    checks = (
        (valid_id(payload["id"]), "machine id"),
        (name is not None, "name"),
        (valid_user(payload["user"]), "login name"),
        (valid_host(payload["host"]), "host"),
        (valid_key(payload["key"]), "key"),
        (valid_key(payload["host_key"]), "host key"),
        *((valid_pq_key(payload[k]), "post-quantum " + ("key" if k == "pq_key" else "host key"))
          for k in _CODE_PQ_FIELDS if k in extra),
    )
    for ok, what in checks:
        if not ok:
            raise PeerError(f"the pairing code has an invalid {what}")
    return {
        "id": payload["id"], "name": name, "user": payload["user"], "host": payload["host"],
        "public_key": payload["key"], "host_key": payload["host_key"],
        "pq_public_key": payload.get("pq_key"), "pq_host_key": payload.get("pq_host_key"),
        "fingerprint": fingerprint(payload),
    }


# -- known_hosts and authorized_keys ------------------------------------------------

def host_alias(peer_id) -> str:
    return f"agentboard-{peer_id}"


def inbound_keys(peer, capable) -> list:
    """The client keys this Mac authorizes for a paired Mac, in order.
    `capable` is inbound_capable()'s value. Two only while the post-quantum
    one has not logged in here yet; after that the Ed25519 one is out."""
    return _trusted(peer, "public_key", "pq_public_key", "pq_key_pending", capable)


def pinned_host_keys(peer, capable) -> list:
    """The ssh host keys this Mac accepts from a paired Mac, by the same
    rule; `capable` is pq_capable()'s value."""
    return _trusted(peer, "host_key", "pq_host_key", "pq_host_pending", capable)


def _trusted(peer, classic, pq, pending, capable) -> list:
    # Not capable means Ed25519 again even for a confirmed key: ssh or sshd
    # here could not use the new one, and the Mac would be locked out.
    if capable is not True or not peer.get(pq):
        keys = [peer.get(classic)]
    elif peer.get(pending):
        keys = [peer.get(classic), peer[pq]]
    else:
        keys = [peer[pq]]
    return [key for key in keys if key]


def _warn_ed25519_again(peer, field, before, after, capability) -> None:
    """Log that a confirmed post-quantum key was just replaced by the Ed25519
    one in authorized_keys or known_hosts, and which check said no. Called
    only after a write that changed the keys from `before` to `after`, so it
    is logged once per change."""
    prefix = dict(_PQ_FIELDS)[field]
    if (peer.get(field) and not peer.get(f"{prefix}_pending")
            and any(map(valid_pq_key, before)) and not any(map(valid_pq_key, after))):
        diag.warn("peers", "pq_ed25519_again", peer=peer["id"], which=_PQ_NAMES[field],
                  capability=capability)


def auth_identity(peer) -> tuple:
    """The keys a paired Mac logs in with. A stream that began under other
    ones ends, and its next connection offers the current ones."""
    return peer.get("public_key"), peer.get("pq_public_key")


def known_hosts_line(peer_id, key) -> str:
    return f"{host_alias(peer_id)} {key}"


def write_known_hosts(home=None, capable=False) -> None:
    """Make peer-keys/known_hosts hold exactly the pinned keys of the Macs in
    config.json (read under the lock, so the last writer has the newest
    list). Writes nothing when it already does."""
    directory = keys_dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    with _locked_dir(directory):
        pins = [(p, known_host_keys(p["id"], home), pinned_host_keys(p, capable))
                for p in configured_peers(_read_config(home))]
        wanted = "".join(known_hosts_line(p["id"], key) + "\n"
                         for p, _, keys in pins for key in keys).encode()
        if wanted or known_hosts_path(home).exists():
            _write_if_changed(known_hosts_path(home), wanted)
    for peer, before, after in pins:
        _warn_ed25519_again(peer, "pq_host_key", before, after, "pq_capable")


def _write_if_changed(path, data) -> None:
    try:
        if path.read_bytes() == data:
            return
    except OSError:
        pass
    _atomic_write(path, data, 0o600)


def _drop_known_hosts(peer_ids, home=None) -> None:
    """Take the pinned keys of `peer_ids` out of known_hosts (all of them
    when None), every other line byte-identical. Needs no capability check,
    so removing a Mac can't fail on one."""
    with _locked_dir(keys_dir(home)):
        path = known_hosts_path(home)
        try:
            lines = path.read_bytes().splitlines(keepends=True)
        except FileNotFoundError:
            lines = []
        gone = None if peer_ids is None else {f"{host_alias(i)} ".encode() for i in peer_ids}
        kept = [] if gone is None else [line for line in lines
                                        if not any(line.startswith(g) for g in gone)]
        _write_if_changed(path, b"".join(kept))


def known_host_keys(peer_id, home=None) -> list:
    """The keys known_hosts pins for a paired Mac now."""
    prefix = f"{host_alias(peer_id)} "
    try:
        lines = known_hosts_path(home).read_text().splitlines()
    except (OSError, ValueError):
        return []
    return [line[len(prefix):].strip() for line in lines if line.startswith(prefix)]


def authorized_keys_path() -> Path:
    return Path.home() / ".ssh" / "authorized_keys"


def gate_bin_path() -> Path:
    """The shim the forced command names: the installed core copy when there
    is one (stable across reinstalls and app moves), else this one."""
    from . import cli
    core_dir = os.environ.get("AGENTBOARD_CORE_DIR")
    installed = (Path(core_dir) if core_dir else
                 Path.home() / ".local" / "share" / "agentboard" / "core") / "bin" / "agentboard"
    return installed if installed.is_file() else cli._bin_path()


# The word that ends a post-quantum line's forced command. This Mac writes it,
# and it is the gate's only way to tell which key logged in: sshd passes the
# forced command nothing about the key or the key exchange.
PQ_WORD = "pq"


def authorized_line(peer_id, public_key, allow_open, bin_path=None) -> str:
    pq = valid_pq_key(public_key)
    if not valid_id(peer_id) or not (pq or valid_key(public_key)):
        raise PeerError("invalid peer id or key")
    bin_path = str(bin_path or gate_bin_path())
    # A quote would make shlex.quote emit `"`, which ends command="..." early;
    # control characters (a newline) would split the line.
    if any(ch in bin_path for ch in '"\'\\') or not bin_path.isprintable():
        raise PeerError(f"the AgentBoard path {bin_path!r} can't be used in authorized_keys")
    command = f"{shlex.quote(bin_path)} peer-gate {peer_id}" + (f" {PQ_WORD}" if pq else "")
    options = "restrict,pty" if allow_open else "restrict"
    line = f'{options},command="{command}" {public_key} {AUTH_MARKER}{peer_id}'
    # One line, and exactly the spaces put there: after the command, the one
    # inside the key, and before the marker (plus any in the quoted path).
    if not line.isprintable() or line.count(" ") != command.count(" ") + 3:
        raise PeerError("invalid authorized_keys line")
    return line


_MARKED_RE = re.compile(r" " + re.escape(AUTH_MARKER) + r"([0-9a-f-]{36})\s*$")


def _marked_id(line: bytes):
    try:
        text = line.decode()
    except UnicodeDecodeError:
        return None
    match = _MARKED_RE.search(text)
    return match.group(1) if match else None


class _Marked:
    """One marked authorized_keys line taken apart: `head` (options and
    forced command), `key`, whether the command ends in the `pq` word, and
    `tail` (the marker). `gate` is the forced command's argv up to and
    including `peer-gate`; None when the command was edited by hand into
    something this code must not rewrite."""

    def __init__(self, line: bytes, peer_id):
        self.key, self.pq, self.gate = None, False, None
        text = line.decode("utf-8", "replace")
        self.newline = "\n" if text.endswith("\n") else ""
        match = re.match(r"\A(?P<head>.*) (?P<key>ssh-\S+ [A-Za-z0-9+/=]+)(?P<tail> "
                         + re.escape(AUTH_MARKER + peer_id) + r"[^\S\n]*)\n?\Z", text)
        if match is None:
            return
        self.head, self.key, self.tail = match["head"], match["key"], match["tail"]
        words = re.findall(r"peer-gate " + peer_id + r"( " + PQ_WORD + r")?\"", self.head)
        command = re.search(r'(?:\A|,)command="((?:[^"\\]|\\.)* peer-gate ' + peer_id
                            + r"(?: " + PQ_WORD + r')?)"', self.head)
        if len(words) != 1 or command is None:
            return
        self.pq = bool(words[0])
        try:
            argv = shlex.split(command[1])
            self.gate = argv[:argv.index("peer-gate") + 1]
        except ValueError:
            return

    def with_key(self, key, peer_id) -> str:
        """This line without its newline, holding `key`: only the key and the
        `pq` word differ."""
        word = f" {PQ_WORD}" if valid_pq_key(key) else ""
        head = re.sub(r"(peer-gate " + peer_id + r")(?: " + PQ_WORD + r')?"',
                      lambda m: f'{m[1]}{word}"', self.head)
        return f"{head} {key}{self.tail}"


def marked_keys(peer_id) -> list:
    """[(key, ends in the `pq` word)] of a paired Mac's authorized_keys lines."""
    try:
        data = authorized_keys_path().read_bytes()
    except OSError:
        return []
    return [(m.key, m.pq) for line in re.split(rb"(?<=\n)", data)
            if _marked_id(line) == peer_id for m in (_Marked(line, peer_id),)]


def _authorized_elsewhere(key, peer_id) -> bool:
    """An authorized_keys line that is not marked for `peer_id` holds `key`:
    the owner's own line, or another Mac's. A marked line for it would take
    that line's logins over, since sshd uses the first line that matches.
    The key is looked for anywhere on the line, which may start with options.
    OSError when the file can't be read."""
    try:
        data = authorized_keys_path().read_bytes()
    except FileNotFoundError:
        return False
    blob = key.split(" ")[1].encode()
    return any(blob in line and _marked_id(line) != peer_id for line in data.split(b"\n"))


_KEY_FIELD_RE = re.compile(rb"[ \t]*ssh-\S+[ \t]+[A-Za-z0-9+/=]+\s")


def _without_pty(line: bytes) -> bytes:
    """An authorized_keys line that permits no terminal: without its `pty`
    option, and with `no-pty` when it has no `restrict` (sshd allows one by
    default). Everything else is byte-identical, and a line sshd doesn't read
    as a key gets nothing added. The options end at the first blank outside
    quotes, and a comma inside quotes separates nothing, as sshd reads them."""
    start = i = len(line) - len(line.lstrip(b" \t"))
    indent, options, quoted = line[:start], [], False
    while i < len(line) and (quoted or line[i] not in b" \t\n"):
        if line[i:i + 2] == b'\\"':
            i += 1
        elif line[i] == ord('"'):
            quoted = not quoted
        elif line[i] == ord(",") and not quoted:
            options.append(line[start:i])
            start = i + 1
        i += 1
    options.append(line[start:i])
    if _KEY_FIELD_RE.match(line):  # no options at all
        return indent + b"no-pty " + line[len(indent):]
    kept = [option for option in options if option.lower() != b"pty"]
    if (_KEY_FIELD_RE.match(line[i:]) and not line.startswith(b"#", len(indent))
            and not {b"restrict", b"no-pty"} & {option.lower() for option in kept}):
        return indent + b",".join([*kept, b"no-pty"]) + line[i:]
    if len(kept) == len(options):
        return line
    return indent + b",".join(kept) + (line[i:] if kept else line[i:].lstrip(b" \t"))


def _withdraw_pty(peer_id) -> None:
    """Withdraw the terminal from a Mac's marked lines (_without_pty). It adds
    no line and changes no key, so it needs no capability or gate check.
    Turning opening on again rebuilds the lines (authorize)."""
    _rewrite_authorized_keys(transform=lambda lines: [
        _without_pty(line) if _marked_id(line) == peer_id else line for line in lines])


def gate_takes_pq(command_argv, run=subprocess.run) -> bool:
    """Whether the gate a line names knows the `pq` word. It may be an older
    core than this one (the app runs its own copy, the line the installed
    one), and would fail after sshd had accepted the key, so ssh would not
    fall back. Asked through --help, never by running the gate with the
    word, which counts as proof of a login."""
    if "peer-gate" not in command_argv:
        return False
    argv = list(command_argv[:command_argv.index("peer-gate") + 1]) + ["--help"]
    result = _run(run, argv)
    return (result is not None and getattr(result, "returncode", 1) == 0
            and "{%s}" % PQ_WORD in (getattr(result, "stdout", None) or ""))


@contextlib.contextmanager
def _locked_dir(directory: Path):
    """flock on the directory itself (no lock file left in ~/.ssh), so two
    AgentBoard edits of authorized_keys never interleave."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        yield
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _rewrite_authorized_keys(keep=None, append=(), dry_run=False, dropped_out=None,
                             transform=None):
    """Rewrite ~/.ssh/authorized_keys keeping every line `keep(line)` accepts
    byte-identical, then appending the `append` lines. Returns the number
    dropped; the dropped lines go into `dropped_out` when given. With
    `transform`, the new lines are `transform(lines)`, called under the lock.

    A symlinked file (a dotfiles checkout) is written through: the link's
    target is rewritten, the link stays. Lines split on "\n" only, as sshd
    reads them. Only an append creates ~/.ssh; with nothing to add, a
    missing directory means there is nothing to remove."""
    if isinstance(append, str):
        append = [append]
    path = Path(os.path.realpath(authorized_keys_path()))
    ssh_dir = path.parent
    if not ssh_dir.exists():
        if dry_run or not append:
            return 0
        ssh_dir.mkdir(mode=0o700, parents=True)
    with _locked_dir(ssh_dir):
        try:
            original = path.read_bytes()
        except FileNotFoundError:
            original = b""
        lines = [line for line in re.split(rb"(?<=\n)", original) if line]
        kept = transform(lines) if transform else [line for line in lines if keep(line)]
        dropped = len(lines) - len(kept)
        if dropped_out is not None:
            dropped_out.extend(line for line in lines if not keep(line))
        for extra in append:
            if kept and not kept[-1].endswith(b"\n"):
                kept[-1] += b"\n"
            kept.append(extra if isinstance(extra, bytes) else extra.encode() + b"\n")
        new = b"".join(kept)
        if dry_run or new == original:
            return dropped
        mode = 0o600
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            pass
        _atomic_write(path, new, mode)
    return dropped


def _marked_with_key(line: bytes, public_key) -> bool:
    """A marked line (any id) that authorizes `public_key`."""
    return (_marked_id(line) is not None
            and f" {public_key} {AUTH_MARKER}".encode() in line)


def authorize(peer_id, keys, allow_open, bin_path=None, same_keys=()) -> tuple:
    """Write one marked line for each of `keys` (inbound_keys()), dropping
    this id's other lines and any marked line of another id that holds one
    of `keys` or `same_keys`: sshd uses the first line that matches a key, so
    a second line would keep that id's switches in force whatever this id's
    say. Returns (lines written, lines dropped) so a caller can undo it with
    `unauthorize`."""
    if isinstance(keys, str):
        keys = [keys]
    written = [authorized_line(peer_id, key, allow_open, bin_path) for key in keys]
    same = {key for key in (*keys, *same_keys) if key}
    dropped = []
    _rewrite_authorized_keys(
        lambda raw: _marked_id(raw) != peer_id
        and not any(_marked_with_key(raw, key) for key in same),
        append=written, dropped_out=dropped)
    return written, dropped


def unauthorize(written, restore=()) -> None:
    """Undo `authorize`: take its lines back out and put back what it dropped."""
    targets = {line.encode() for line in written}
    _rewrite_authorized_keys(lambda raw: raw.rstrip(b"\n") not in targets, append=list(restore))


def deauthorize(peer_id=None, dry_run=False) -> int:
    """Remove the marked line of `peer_id` (every marked line when None)."""
    if peer_id is None:
        return _rewrite_authorized_keys(lambda raw: _marked_id(raw) is None, dry_run=dry_run)
    return _rewrite_authorized_keys(lambda raw: _marked_id(raw) != peer_id, dry_run=dry_run)


def authorized_ids() -> set:
    try:
        lines = authorized_keys_path().read_bytes().splitlines()
    except OSError:
        return set()
    return {peer_id for line in lines if (peer_id := _marked_id(line))}


# -- keeping the files in step with config.json ---------------------------------------

def _read_config(home=None) -> dict:
    """config.json, {} when there is none; MalformedConfigError or OSError
    rather than an empty config when it can't be read, so a damaged file
    never reads as "no Macs are paired"."""
    try:
        data = json.loads(config_file(home).read_text())
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise MalformedConfigError(f"{config_file(home)} is not valid JSON ({exc})")
    if not isinstance(data, dict):
        raise MalformedConfigError(f"{config_file(home)} is not a JSON object")
    return data


def reconcile_trust(home=None, run=subprocess.run) -> bool:
    """Make authorized_keys hold exactly inbound_keys() and known_hosts
    exactly pinned_host_keys() for every paired Mac. This is what moves a Mac
    to post-quantum keys after its macOS update, adds and later drops the
    second line during the automatic switch, and repairs a pairing or a
    switch that stopped between two writes.

    A Mac without a marked line gets none (its owner took it out). Nothing
    is written when all is right. Never raises. Returns False when it has to
    be tried again soon: the capability is unknown, or a write failed."""
    if not config_file(home).exists():
        return True
    capable = pq_capable(run)
    inbound, unknown = capable, capable is None
    if capable:
        try:
            uses_pq = any(p["pq_public_key"] for p in configured_peers(_read_config(home)))
        except (OSError, PeerError) as exc:
            diag.warn("peers", "reconcile_failed", file="config.json", exc=type(exc).__name__)
            return False
        # None when not asked: a key stored from here on waits for the next run.
        inbound = inbound_capable(run) if uses_pq else None
        unknown = uses_pq and inbound is None
    if unknown:
        diag.warn("peers", "pq_probe_failed")
        return False
    done = True
    for name, step in (("authorized_keys", lambda: _reconcile_authorized(home, capable, inbound, run)),
                       ("known_hosts", lambda: write_known_hosts(home, capable))):
        try:
            step()
        except Exception as exc:  # one file's failure never stops the other
            diag.warn("peers", "reconcile_failed", file=name, exc=type(exc).__name__)
            done = False
    return done


def _reconcile_authorized(home, capable, inbound, run) -> None:
    def plan(lines, config, verdicts):
        """(new lines, gates still to ask, warnings, changes). `verdicts` maps
        a gate's argv to gate_takes_pq()'s answer, asked outside the lock.
        `changes` is [(peer, keys before, keys after)]. None among the gates
        is a Mac that got a key after the capability was decided."""
        out, ask, warnings, changes, seen, entries = list(lines), [], [], [], {}, {}
        for peer in configured_peers(config):
            if inbound is None and peer["pq_public_key"]:
                ask.append(None)
                continue
            entries[peer["id"]] = peer
            seen[peer["id"]] = inbound_keys(peer, inbound)
        at = {}
        for index, line in enumerate(lines):
            if (peer_id := _marked_id(line)) in seen:
                at.setdefault(peer_id, []).append(index)
        for peer_id, places in at.items():
            wanted = [(key, valid_pq_key(key)) for key in seen[peer_id]]
            marked = [_Marked(lines[i], peer_id) for i in places]
            current = [(m.key, m.pq) for m in marked]
            template = marked[0]
            if not wanted or current == wanted:
                continue
            if template.gate is None:
                warnings.append(("pq_line_unrecognised", peer_id))
                continue
            if any(pair[1] and pair not in current for pair in wanted):
                gate = tuple(template.gate)
                if gate not in verdicts:
                    ask.append(gate)
                    continue
                if not verdicts[gate]:
                    warnings.append(("pq_gate_too_old", peer_id))
                    continue
            new = [template.with_key(key, peer_id) for key, _pq in wanted]
            out[places[0]] = ("\n".join(new) + template.newline).encode()
            for index in places[1:]:
                out[index] = b""
            changes.append((entries[peer_id], [m.key for m in marked], seen[peer_id]))
        return [line for line in out if line], ask, warnings, changes

    if not authorized_keys_path().exists():
        return
    lines = [line for line in re.split(rb"(?<=\n)", authorized_keys_path().read_bytes()) if line]
    verdicts = {gate: gate_takes_pq(gate, run)
                for gate in plan(lines, _read_config(home), {})[1] if gate}
    # Read again under the lock: a Mac removed meanwhile keeps no line, and
    # one whose gate was not asked yet waits for the next run.
    missed, changed = [], []

    def transform(lines):
        new, ask, warnings, changes = plan(lines, _read_config(home), verdicts)
        missed.extend(ask)
        changed.extend(changes)
        for event, peer_id in warnings:
            diag.warn("peers", event, peer=peer_id)
        return new

    _rewrite_authorized_keys(transform=transform)
    for peer, before, after in changed:
        _warn_ed25519_again(peer, "pq_public_key", before, after, _refusing(capable))
    if missed:
        raise PeerError("a new line to check")


def _refusing(capable) -> str:
    """The check that says no to a post-quantum login key, for the log."""
    return "inbound_capable" if capable else "pq_capable"


def _warn_rewritten(peer, dropped, keys, capable) -> None:
    """_warn_ed25519_again for a Mac whose `dropped` lines authorize() replaced."""
    before = [_Marked(line, marked).key for line in dropped if (marked := _marked_id(line))]
    _warn_ed25519_again(peer, "pq_public_key", before, keys, _refusing(capable))


# -- the automatic switch to post-quantum keys ----------------------------------------

class _NoChange(Exception):
    """Raised in an update_config mutate to write nothing."""


_pq_warned = set()
_PQ_WARN_CAP = 200  # a Mac sending a new key every line must not fill the log


def _warn_once(event, **fields):
    """A line arrives every 15 s; what is wrong with its keys is logged once."""
    if (key := (event, *sorted(fields.items()))) not in _pq_warned and len(_pq_warned) < _PQ_WARN_CAP:
        _pq_warned.add(key)
        diag.warn("peers", event, **fields)


def _raw_entry(data, peer_id):
    raw = data.get("peers") if isinstance(data.get("peers"), list) else []
    return next((p for p in raw if isinstance(p, dict) and p.get("id") == peer_id
                 and _clean_peer(p)), None)


def _claimed_elsewhere(config, entry, field, key) -> bool:
    """`key` is already another Mac's, or this Mac's key of the other kind:
    a paired Mac may only send keys that are its own."""
    return any(key == peer[name] for peer in configured_peers(config) for name, _ in _PQ_FIELDS
               if not (peer["id"] == entry["id"] and name == field))


def accept_pq_keys(link_peer, offered, home=None, capable=None) -> dict:
    """Store the post-quantum keys a paired Mac sent in an export line, as
    pending. Only for a line read from a connection this Mac opened to it:
    key exchange pinned, host key checked. `link_peer` is the entry that
    connection was made from.

    An empty field takes the key. A stored key, pending or not, is never
    replaced: that takes pairing again by hand. Returns what to show:
    {offered, conflict, refused, invalid}. Never raises."""
    result = {"offered": {"key": bool(offered.get("key")), "host_key": bool(offered.get("host_key"))},
              "conflict": [], "refused": [], "invalid": list(offered.get("invalid") or [])}
    if capable is not True:
        return result
    try:
        _accept_pq_keys(link_peer, offered, result, home)
    except _NoChange:
        pass
    except (OSError, PeerError) as exc:
        diag.warn("peers", "pq_store_failed", peer=link_peer["id"], exc=type(exc).__name__)
    return result


_LINK_FIELDS_CHECKED = ("public_key", "host_key", "pq_host_key", "host", "user")


def _accept_pq_keys(link_peer, offered, result, home):
    peer_id = link_peer["id"]
    own = {own_pq_key(home), _read_public(PQ_HOST_KEY_PATH)[0]}

    def check(config):
        """{field: key} to store, filling in result's lists."""
        entry = find_peer(config, peer_id)
        result["conflict"], result["refused"] = [], []
        if entry is None or any(entry.get(f) != link_peer.get(f) for f in _LINK_FIELDS_CHECKED
                                if f != "pq_host_key"):
            return {}
        take = {}
        for field, name in _PQ_NAMES.items():
            key = offered.get(name)
            if not key or entry[field] == key:
                continue
            if entry[field]:
                result["conflict"].append(name)
                _warn_once("pq_key_conflict", peer=peer_id, which=name,
                           fingerprint=key_fingerprint(key))
            elif (key in own or offered.get("key") == offered.get("host_key")
                  or _claimed_elsewhere(config, entry, field, key)):
                result["refused"].append(name)
                _warn_once("pq_key_refused", peer=peer_id, which=name,
                           fingerprint=key_fingerprint(key))
            elif name == "key" and _authorized_elsewhere(key, peer_id):
                result["refused"].append(name)
                _warn_once("pq_key_refused", peer=peer_id, which=name,
                           fingerprint=key_fingerprint(key), found_in="authorized_keys")
            else:
                take[field] = key
        # Paired again, or the host key stored, since this connection began:
        # the next connection's lines decide.
        return take if entry["pq_host_key"] == link_peer.get("pq_host_key") else {}

    if not check(_read_config(home)):
        return
    stored = {}

    def mutate(data):
        # Everything again under the config lock, authorized_keys included:
        # two links storing at the same moment can't both take one key.
        stored.update(check(data))
        raw = _raw_entry(data, peer_id)
        if not stored or raw is None:
            raise _NoChange
        for field, prefix in _PQ_FIELDS:
            if field in stored:
                raw[field] = stored[field]
                raw[f"{prefix}_pending"] = True
                raw[f"{prefix}_source"] = "sync"
                raw.pop(f"{prefix}_at", None)

    update_config(mutate, home)
    for field, key in stored.items():
        diag.info("peers", "pq_key_accepted", peer=peer_id, which=_PQ_NAMES[field],
                  fingerprint=key_fingerprint(key))


def _confirm_pq(peer_id, field, prefix, key, home, event) -> bool:
    """Clear a key's pending flag if the entry still holds `key`. True when
    it is confirmed now; never raises."""
    def mutate(data):
        raw = _raw_entry(data, peer_id)
        if raw is None or raw.get(field) != key or raw.get(f"{prefix}_pending") is not True:
            raise _NoChange
        raw.pop(f"{prefix}_pending")
        raw[f"{prefix}_at"] = now_iso()

    try:
        update_config(mutate, home)
    except _NoChange:
        return False
    except (OSError, PeerError) as exc:
        diag.warn("peers", "pq_store_failed", peer=peer_id, exc=type(exc).__name__)
        return False
    diag.info("peers", event, peer=peer_id, fingerprint=key_fingerprint(key))
    touch_stamp(home)
    return True


def pq_line_present(peer) -> bool:
    """A marked line of that Mac holds its post-quantum key and the `pq` word."""
    return bool(peer.get("pq_public_key")) and (peer["pq_public_key"], True) in marked_keys(peer["id"])


def confirm_pq_login(peer_id, home=None) -> bool:
    """The gate runs under the `pq` line, so sshd has just accepted that
    Mac's post-quantum key: it works, and the Ed25519 one can go
    (reconcile_trust drops its line). Never raises."""
    try:
        peer = find_peer(load_config(home), peer_id)
        if peer is None or not peer["pq_key_pending"] or not pq_line_present(peer):
            return False
        return _confirm_pq(peer_id, "pq_public_key", "pq_key", peer["pq_public_key"], home,
                           "pq_key_confirmed")
    except Exception as exc:  # the verb still runs
        diag.warn("peers", "pq_store_failed", peer=peer_id, exc=type(exc).__name__)
        return False


def confirm_pq_host(peer_id, key, home=None) -> bool:
    """A connection that accepted only `key` as the host key delivered a
    valid line: that Mac's sshd serves it. Never raises."""
    return _confirm_pq(peer_id, "pq_host_key", "pq_host", key, home, "pq_host_confirmed")


def remote_login_status(connect=socket.create_connection) -> str:
    """on | off | unknown, from a bounded connect to sshd on loopback."""
    try:
        sock = connect(("127.0.0.1", REMOTE_LOGIN_PORT), timeout=0.5)
    except ConnectionRefusedError:
        return "off"
    except OSError:
        return "unknown"
    try:
        sock.close()
    except OSError:
        pass
    return "on"


# -- peer management (the `peers` subcommand's core) ---------------------------------

OWN_CODE_ERROR = "that is this Mac's own pairing code; paste it on the other Mac"
COPIED_IDENTITY_ERROR = (
    "this code comes from another Mac that has this Mac's AgentBoard identity: its AgentBoard "
    "data folder was copied from this one (by Migration Assistant or a restored backup), so "
    "the two can't be paired. On that other Mac, quit AgentBoard, move machine.json and the "
    "peer-keys folder from ~/Library/Application Support/AgentBoard to the Trash, open "
    "AgentBoard again, and copy its new pairing code")


def code_relation(parsed, home=None, host_key_path=HOST_KEY_PATH) -> str | None:
    """"own" when the code is this Mac's own, "copied" when it carries this
    Mac's machine id but another Mac's ssh host key (a data folder copied
    to a second Mac), else None."""
    machine = read_machine(home)
    if not machine or machine["id"] != parsed["id"]:
        return None
    host_key = read_host_key(host_key_path)
    if host_key is not None and host_key != parsed["host_key"]:
        return "copied"
    return "own"


def replaced_entry(config, parsed) -> dict | None:
    """The paired Mac a code would replace: the same id, else the same key
    (that Mac paired again under a new id)."""
    entries = configured_peers(config)
    return (next((p for p in entries if p["id"] == parsed["id"]), None)
            or next((p for p in entries if _same_login_key(p, parsed)), None))


def _same_login_key(entry, peer) -> bool:
    """Both entries hold the same client key, of either type: one Mac."""
    return any(peer.get(field) and entry.get(field) == peer[field]
               for field in ("public_key", "pq_public_key"))


GATE_TOO_OLD_ERROR = ("the installed AgentBoard command is older than this app; "
                      "run scripts/install.sh")


def _write_capabilities(config, parsed, run) -> tuple:
    """(pq_capable, inbound_capable) for a change that rewrites key lines;
    PeerError when they can't be told and any Mac involved has a
    post-quantum key, since guessing would take a key away. No probe runs
    while no Mac has one."""
    if not any(p.get(field) for p in (*configured_peers(config), parsed or {})
               for field, _ in _PQ_FIELDS):
        return False, False
    capable, inbound = pq_capable(run), inbound_capable(run)
    if capable is None or inbound is None:
        raise PeerError(PROBE_ERROR)
    return capable, inbound


def _keys_to_authorize(peer, inbound, bin_path, run) -> list:
    """inbound_keys(), after checking that the gate their lines will name
    takes the `pq` word."""
    keys = inbound_keys(peer, inbound)
    if any(valid_pq_key(key) for key in keys) and not gate_takes_pq(
            [str(bin_path or gate_bin_path()), "peer-gate"], run):
        raise PeerError(GATE_TOO_OLD_ERROR)
    return keys


def add_peer(code, home=None, host=None, name=None, allow_open=None, bin_path=None,
             host_key_path=HOST_KEY_PATH, run=subprocess.run) -> dict:
    """Pair with the Mac a code names. Pairing again (same id, or the same
    key under a new id) replaces that entry and keeps its "allow opening"
    switch and host unless `allow_open`/`host` are given; a new Mac starts
    with opening allowed and the code's host."""
    parsed = parse_code(code)
    relation = code_relation(parsed, home, host_key_path)
    if relation == "own":
        raise PeerError(OWN_CODE_ERROR)
    if relation == "copied":
        raise PeerError(COPIED_IDENTITY_ERROR)
    if host is not None and not valid_host(host):
        raise PeerError(f"invalid host: {host!r}")
    if name is not None and clean_name(name) is None:
        raise PeerError(f"invalid name: {name!r}")
    ensure_machine(home)
    config = load_config(home)
    capable, inbound = _write_capabilities(config, parsed, run)
    previous = replaced_entry(config, parsed)
    if allow_open is None:
        allow_open = previous["allow_open"] if previous else True
    if host is None and previous and valid_host(previous.get("host")):
        host = previous["host"]
    peer = {
        "id": parsed["id"],
        "name": clean_name(name) if name else parsed["name"],
        "host": host or parsed["host"],
        "user": parsed["user"],
        "allow_open": bool(allow_open),
        "public_key": parsed["public_key"],
        "host_key": parsed["host_key"],
        # Kept so Settings shows the fingerprint the code had, unchanged by
        # a later host or name edit.
        "fingerprint": parsed["fingerprint"],
    }
    # The code is the whole truth about that Mac's keys now: one it lacks is
    # gone from the entry, and one it has needs no proof.
    for field, prefix in _PQ_FIELDS:
        if parsed[field]:
            peer.update({field: parsed[field], f"{prefix}_source": "code", f"{prefix}_at": now_iso()})
    keys = _keys_to_authorize(peer, inbound, bin_path, run)
    # A name set here survives pairing again, like the switch and the host.
    # `--name` other than the code's is a rename, so it is the alias: the
    # name the Mac sends on its first sync would otherwise replace it.
    if name and clean_name(name) != parsed["name"]:
        peer["alias"] = clean_name(name)
    elif previous and previous.get("alias"):
        peer["alias"] = previous["alias"]

    replaced = []

    def mutate(data):
        raw = data.get("peers") if isinstance(data.get("peers"), list) else []
        keep = []
        for p in raw:
            if isinstance(p, dict) and p.get("id") == peer["id"]:
                continue
            # The same key under another id is the same Mac re-paired with a
            # new id (its machine.json was lost): this add replaces it, so
            # one key never has two entries with different switches.
            if isinstance(p, dict) and _same_login_key(p, peer):
                replaced.append(p.get("id"))
                continue
            keep.append(p)
        data["peers"] = keep + [peer]

    # authorized_keys first: a key line whose id is not in config.json is
    # refused by the gate, so a failure below never leaves a half-paired Mac
    # that looks paired in Settings. If the config write then fails, the
    # line is taken back out and the previous ones restored.
    try:
        written, dropped = authorize(peer["id"], keys, peer["allow_open"], bin_path,
                                     same_keys=auth_identity(peer))
    except OSError as exc:
        raise PeerError(f"couldn't update {authorized_keys_path()} ({exc.strerror or type(exc).__name__})")
    try:
        update_config(mutate, home)
    except (OSError, PeerError) as exc:
        try:
            unauthorize(written, dropped)
        except OSError as undo_exc:
            diag.warn("peers", "add_rollback_failed", peer=peer["id"],
                      error=undo_exc.strerror or type(undo_exc).__name__)
        if isinstance(exc, PeerError):
            raise
        raise PeerError(f"couldn't save the machine ({exc.strerror or type(exc).__name__})")
    _warn_rewritten(peer, dropped, keys, capable)
    try:
        write_known_hosts(home, capable)
    except OSError as exc:
        raise PeerError(f"couldn't save the machine ({exc.strerror or type(exc).__name__})")
    for old_id in replaced:
        if valid_id(old_id):
            try:
                cache_path(old_id, home).unlink()
            except OSError:
                pass
    if replaced:
        touch_stamp(home)
    diag.info("peers", "added", peer=peer["id"], host=peer["host"], replaced=len(replaced))
    return dict(peer)


def remove_peer(peer_id=None, home=None, dry_run=False) -> int:
    """Remove one peer (or all when None) from config, known_hosts, its cache
    and authorized_keys. Returns how many authorized_keys lines went."""
    removed_ids = []

    def mutate(data):
        raw = data.get("peers") if isinstance(data.get("peers"), list) else []
        keep = []
        for p in raw:
            pid = p.get("id") if isinstance(p, dict) else None
            if peer_id is None or pid == peer_id:
                removed_ids.append(pid)
            else:
                keep.append(p)
        data["peers"] = keep

    # authorized_keys first: access to this Mac goes even when config.json
    # can't be edited (uninstall's --all tolerates a malformed one).
    dropped = deauthorize(peer_id, dry_run=dry_run)
    if not dry_run and (config_file(home).exists() or peer_id is not None):
        try:
            config = update_config(mutate, home)
        except MalformedConfigError:
            if peer_id is not None:
                raise
            diag.warn("peers", "remove_config_skipped", reason="malformed config.json")
            config = None
        if config is not None and keys_dir(home).exists():
            _drop_known_hosts(None if peer_id is None else [peer_id], home)
        for pid in removed_ids:
            if valid_id(pid):
                try:
                    cache_path(pid, home).unlink()
                except OSError:
                    pass
        if removed_ids:
            touch_stamp(home)
    diag.info("peers", "removed", peer=peer_id or "all", lines=dropped, dry_run=dry_run)
    return dropped


def set_peer(peer_id, home=None, host=None, name=None, allow_open=None, bin_path=None,
             dismiss_address=None, alias=None, clear_alias=False, run=subprocess.run) -> dict:
    """Change a paired Mac's host, name or allow-opening switch, stop
    suggesting an address it advertises (`dismiss_address`), or set or clear
    the name this Mac shows for it (`alias`, `clear_alias`). `name` is only
    the fallback shown until its first sync tells its own name.

    Turning opening on is checked before anything is written, since it writes
    key lines. Turning it off only takes access away, so no check can refuse
    it: the gate reads the switch from config.json, which is written first,
    and key lines that permit no terminal are the second layer."""
    if host is not None and not valid_host(host):
        raise PeerError(f"invalid host: {host!r}")
    if dismiss_address is not None and not valid_host(dismiss_address):
        raise PeerError(f"invalid address: {dismiss_address!r}")
    if name is not None and clean_name(name) is None:
        raise PeerError(f"invalid name: {name!r}")
    if alias is not None and not clear_alias and clean_name(alias) is None:
        raise PeerError(f"invalid alias: {alias!r}")
    found = {}

    def mutate(data):
        raw = data.get("peers") if isinstance(data.get("peers"), list) else []
        for p in raw:
            if isinstance(p, dict) and p.get("id") == peer_id:
                if host is not None:
                    p["host"] = host
                if name is not None:
                    p["name"] = clean_name(name)
                if allow_open is not None:
                    p["allow_open"] = bool(allow_open)
                if dismiss_address is not None:
                    p["dismissed_address"] = dismiss_address
                if clear_alias:
                    p.pop("alias", None)
                elif alias is not None:
                    p["alias"] = clean_name(alias)
                found["peer"] = p

    config = load_config(home)
    peer = find_peer(config, peer_id)
    if peer is None:
        raise PeerError(f"no paired machine with id {peer_id}")
    if allow_open:
        capable, inbound = _write_capabilities(config, None, run)
        _keys_to_authorize(peer, inbound, bin_path, run)
    update_config(mutate, home)
    touch_stamp(home)
    peer = find_peer(load_config(home), peer_id)
    try:
        if allow_open and (keys := inbound_keys(peer, inbound)):
            _, dropped = authorize(peer_id, keys, peer["allow_open"], bin_path)
            _warn_rewritten(peer, dropped, keys, capable)
        elif allow_open is not None and not allow_open:
            _withdraw_pty(peer_id)
    except OSError as exc:
        raise PeerError(f"opening is {'on' if allow_open else 'off'} now, but couldn't update "
                        f"{authorized_keys_path()} ({exc.strerror or type(exc).__name__})")
    return peer


def set_share(level, home=None) -> None:
    if level not in SHARE_LEVELS:
        raise PeerError(f"share level must be one of {', '.join(SHARE_LEVELS)}")
    update_config(lambda data: data.__setitem__("peer_share", level), home)
    touch_stamp(home)


# -- cache files --------------------------------------------------------------------

def peers_dir(home=None) -> Path:
    return _home(home) / PEERS_DIR


def cache_path(peer_id, home=None) -> Path:
    return peers_dir(home) / f"{peer_id}.json"


def stamp_path(home=None) -> Path:
    return _home(home) / STAMP_FILE


def touch_stamp(home=None, now=None) -> None:
    try:
        _atomic_write(stamp_path(home), (now_iso(now) + "\n").encode(), 0o644)
    except OSError as exc:
        diag.debug("peers", "stamp_failed", exc=type(exc).__name__)


def read_cache(peer_id, home=None) -> dict | None:
    try:
        data = json.loads(cache_path(peer_id, home).read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        diag.debug("peers", "cache_unreadable", peer=peer_id, exc=type(exc).__name__)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("sessions", []), list):
        diag.debug("peers", "cache_unreadable", peer=peer_id, exc="shape")
        return None
    return data


def write_cache(peer_id, data, home=None, now=None) -> None:
    _atomic_write(cache_path(peer_id, home), json.dumps(data).encode(), 0o600)
    touch_stamp(home, now)


def peer_status(cache, now) -> tuple:
    """(status, last_seen_at) for a peer from its cache: `online` only while
    lines keep arriving; a cache without a recent line is `offline` whatever
    status peer-sync last wrote (it may not be running at all)."""
    if not cache:
        return "never", None
    last_seen = cache.get("last_seen_at")
    seen = parse_ts(last_seen)
    status = cache.get("status") if isinstance(cache.get("status"), str) else "offline"
    if status in ("incompatible", "error"):
        return status, last_seen
    if seen is None or (now - seen).total_seconds() > OFFLINE_AFTER_SECS:
        return "offline", last_seen
    return ("online" if status == "online" else status), last_seen


# -- export (serving side) -------------------------------------------------------------

_TIMES = ("started_at", "updated_at", "ended_at", "turn_finished_at")
# waiting_reason can hold a note's headline, and a title that falls back
# to the first prompt is prompt text, so neither leaves below `full`.
_STATE_FIELDS = (
    "tool", "session_id", "state", "auto_done",
    "alive", "interactive", *_TIMES, "turn_prompt_kind", "background_tasks",
    "turn_ends_background_wait",
)
_TITLE_FIELDS = _STATE_FIELDS + (
    "title", "title_source", "project", "branch", "notes_count", "denials_count",
    "desktop", "tmux", "entrypoint", "done_reason",
)
_FULL_FIELDS = _TITLE_FIELDS + (
    "waiting_reason", "cwd", "first_prompt", "last_prompt", "last_assistant", "status_text", "model",
    "context_tokens", "context_at", "permission_mode", "tmux_session", "remote_control_url",
)


def remote_open_for(entry, allow_open, level="full") -> str | None:
    """How a click on the peer opens this session: `tmux` (live, in tmux),
    `remote-control` (live and served by Claude Code Remote Control, at the
    `full` share level only, since its URL opens the whole conversation),
    `resume` (its process ended), `screen` (live, anywhere else), or None."""
    if not allow_open:
        return None
    if entry.get("alive"):
        if entry.get("tmux"):
            return "tmux"
        if level == "full" and entry.get("remote_control_url"):
            return "remote-control"
        return "screen"
    if entry.get("resume_command"):
        return "resume"
    return None


def export_entry(entry, level, allow_open) -> dict:
    fields = {"full": _FULL_FIELDS, "titles": _TITLE_FIELDS}.get(level, _STATE_FIELDS)
    out = {name: entry.get(name) for name in fields}
    triage = entry.get("triage") or {}
    out["triage"] = {"status": triage.get("status") or "open", "until": triage.get("until")}
    if level == "full":
        out["triage"]["note"] = triage.get("note")
        out["links"] = entry.get("links") or []
        out["notes"] = entry.get("notes") or []
        out["denials"] = entry.get("denials") or []
    elif level == "titles":
        out["links"] = entry.get("links") or []
        if entry.get("title_source") == "fallback":
            out["title"] = entry.get("project") or entry.get("tool")
    else:
        out["title"] = entry.get("project") or entry.get("tool")
    out["remote_open"] = remote_open_for(entry, allow_open, level)
    return out


def build_export(conn, level, allow_open=True, home=None, now=None, snapshot=None,
                 address=None, pq=None) -> dict:
    """One export line: this Mac's own sessions (never ones received from a
    peer) at share level `level`, the address it advertises (`address`,
    when given) so a paired Mac can offer to switch to it, and at every level
    its public post-quantum keys (`pq`: {key, host_key, old_key_windows})."""
    if snapshot is None:
        from . import cli
        snapshot = cli.build_snapshot(conn, now=now, include_peers=False)
    machine = read_machine(home) or {"id": None, "name": None}
    # A session id the receiver would refuse (it rejects the whole line) is
    # left out here instead.
    local = [e for e in snapshot.get("sessions", []) if not e.get("machine")
             and isinstance(e.get("session_id"), str) and _SESSION_ID_RE.match(e["session_id"])]
    sessions = [export_entry(e, level, allow_open) for e in _within_cap(local, MAX_SESSIONS)]
    if len(sessions) < len(local):
        diag.debug("peers", "export_capped", sessions=len(local), sent=len(sessions))
    export = {
        "v": PROTOCOL_VERSION,
        "machine": {"id": machine["id"], "name": machine["name"]},
        "generated_at": now_iso(now),
        "share": level,
        "sessions": sessions,
    }
    if address is not None and valid_host(address):
        export["advertised_address"] = address
    if pq is not None:
        export["pq"] = {k: pq.get(k) for k in ("key", "host_key", "old_key_windows")}
    return export


def _send_rank(entry):
    """Which sessions an over-large export keeps: live and needs_you ones
    first, then the most recently updated."""
    urgent = bool(entry.get("alive")) or entry.get("state") == "needs_you"
    updated = parse_ts(entry.get("updated_at"))
    return (0 if urgent else 1, -(updated.timestamp() if updated else 0.0))


def _within_cap(entries, limit):
    """`entries` cut to the `limit` best by _send_rank, in their own order."""
    if len(entries) <= limit:
        return list(entries)
    keep = {id(e) for e in sorted(entries, key=_send_rank)[:limit]}
    return [e for e in entries if id(e) in keep]


def encode_export(export) -> str:
    """One export as a JSON line the receiver accepts: within MAX_SESSIONS
    (build_export already caps) and MAX_LINE_BYTES, dropping the lowest
    ranked sessions until it fits."""
    line = json.dumps(export, separators=(",", ":"))
    sessions = export.get("sessions") or []
    while len(line.encode()) > MAX_LINE_BYTES and sessions:
        sessions = _within_cap(sessions, len(sessions) * 4 // 5)
        line = json.dumps({**export, "sessions": sessions}, separators=(",", ":"))
    return line


# What a peer's `error` is about (peer_sync._SSH_ERRORS), so the app can say
# what to fix: `address` and `unreachable` point at the peer's address.
ERROR_KINDS = ("address", "unreachable", "host_key", "auth", "remote_login", "refused", "kex")


def rejection_error(reason, sessions=None) -> str:
    """What Settings shows for a peer whose lines this Mac rejects."""
    if reason in ("too large", "too many sessions"):
        count = f" ({sessions} sessions)" if sessions else ""
        return f"its board is too large to sync{count}; update both Macs"
    if reason == "incompatible":
        return "it runs an incompatible AgentBoard version; update both Macs"
    if reason == "machine mismatch":
        return "it reports a different machine id; remove it and pair it again"
    return f"it sent data this Mac can't read ({reason}); update both Macs"


# -- validation of received lines (receiving side's trust boundary) ----------------------

MAX_LINE_BYTES = 8 * 1024 * 1024
MAX_SESSIONS = 500
MAX_TEXT = 4000
MAX_SHORT = 512
MAX_LIST = 50
_TOOLS = ("claude", "codex")
_STATES = ("needs_you", "interrupted", "running", "review", "unconcluded", "snoozed", "done")
_REMOTE_OPEN = ("tmux", "resume", "screen", "remote-control")
# First character alphanumeric, so an id never reads as a CLI option.
_SESSION_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_REMOTE_CONTROL_URL_RE = re.compile(r"\Ahttps://claude\.ai/code/session_[A-Za-z0-9]{10,64}\Z")

# field -> (kind, cap)
_FIELD_TYPES = {
    "state": ("enum", _STATES),
    "waiting_reason": ("str", MAX_SHORT),
    "auto_done": ("bool", None),
    "done_reason": ("str", MAX_SHORT),
    "alive": ("bool", None),
    "interactive": ("bool", None),
    "started_at": ("ts", None),
    "updated_at": ("ts", None),
    "ended_at": ("ts", None),
    "turn_finished_at": ("ts", None),
    "turn_prompt_kind": ("str", 64),
    "background_tasks": ("int", None),
    "turn_ends_background_wait": ("bool", None),
    "title": ("str", MAX_SHORT),
    "title_source": ("str", 64),
    "project": ("str", MAX_SHORT),
    "branch": ("str", MAX_SHORT),
    "notes_count": ("int", None),
    "denials_count": ("int", None),
    "desktop": ("bool", None),
    "tmux": ("bool", None),
    "entrypoint": ("str", 64),
    "cwd": ("str", 4096),
    "first_prompt": ("str", MAX_TEXT),
    "last_prompt": ("str", MAX_TEXT),
    "last_assistant": ("str", MAX_TEXT),
    "status_text": ("str", MAX_SHORT),
    "model": ("str", 128),
    "context_tokens": ("int", None),
    "context_at": ("ts", None),
    "permission_mode": ("str", 64),
    "tmux_session": ("str", MAX_SHORT),
    "remote_open": ("enum", _REMOTE_OPEN),
    "remote_control_url": ("str", 128),
}
_LINK_FIELDS = {"kind": 16, "ref": MAX_SHORT, "url": 2048, "state": 32, "title": MAX_SHORT,
                "branch": MAX_SHORT}
_NOTE_FIELDS = {"kind": 32, "text": MAX_TEXT, "headline": MAX_SHORT, "ts": 40, "last_ts": 40,
                "source": 64}
_DENIAL_STR_FIELDS = {"tool_name": 128, "reason": 400, "ts": 40, "mcp_server": 128}


class LineRejected(Exception):
    def __init__(self, reason, sessions=None):
        super().__init__(reason)
        self.sessions = sessions


def _check(kind, cap, value):
    if value is None:
        return None
    if kind == "str":
        if not isinstance(value, str):
            raise LineRejected("type")
        # json.loads keeps a lone surrogate ("\ud800"); written back into the
        # snapshot it makes Foundation reject the whole document, so the
        # board would stop updating. Replaced here (as "?").
        return value[:cap].encode("utf-8", "replace").decode("utf-8")
    if kind == "ts":
        if not isinstance(value, str) or len(value) > 40 or not value.isascii() \
                or parse_ts(value) is None:
            raise LineRejected("timestamp")
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise LineRejected("type")
        return value
    if kind == "int":
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 2 ** 53:
            raise LineRejected("type")
        return value
    if kind == "enum":
        if value not in cap:
            raise LineRejected("enum")
        return value
    raise LineRejected("kind")


def _clean_strs(item, spec):
    if not isinstance(item, dict):
        raise LineRejected("type")
    out = {}
    for name, cap in spec.items():
        out[name] = _check("str", cap, item.get(name))
    return out


def _clean_session(raw) -> dict:
    if not isinstance(raw, dict):
        raise LineRejected("session")
    tool, session_id = raw.get("tool"), raw.get("session_id")
    if tool not in _TOOLS or not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        raise LineRejected("session id")
    out = {"tool": tool, "session_id": session_id}
    for name, (kind, cap) in _FIELD_TYPES.items():
        out[name] = _check(kind, cap, raw.get(name))
    if out["state"] is None:
        raise LineRejected("state")
    # Only a Remote Control URL of the one known shape is ever opened.
    url = out["remote_control_url"]
    if url is not None and not _REMOTE_CONTROL_URL_RE.match(url):
        out["remote_control_url"] = None
    if out["remote_open"] == "remote-control" and out["remote_control_url"] is None:
        out["remote_open"] = "screen"
    triage = raw.get("triage") if isinstance(raw.get("triage"), dict) else {}
    out["triage"] = {
        "status": triage.get("status") if triage.get("status") in ("open", "done", "snoozed") else "open",
        "until": _check("ts", None, triage.get("until")),
        "note": _check("str", MAX_SHORT, triage.get("note")),
    }
    links = raw.get("links") or []
    notes = raw.get("notes") or []
    denials = raw.get("denials") or []
    if not all(isinstance(v, list) for v in (links, notes, denials)):
        raise LineRejected("type")
    out["links"] = []
    for link in links[:MAX_LIST]:
        clean = _clean_strs(link, _LINK_FIELDS)
        clean["owned"] = link.get("owned") is True
        clean["awaits_you"] = link.get("awaits_you") is True
        if clean["url"] and not re.match(r"^https?://", clean["url"]):
            clean["url"] = None
        out["links"].append(clean)
    out["notes"] = []
    for note in notes[:MAX_LIST]:
        clean = _clean_strs(note, _NOTE_FIELDS)
        clean["id"] = _check("int", None, note.get("id")) or 0
        clean["count"] = _check("int", None, note.get("count")) or 1
        out["notes"].append(clean)
    out["denials"] = []
    for denial in denials[:MAX_LIST]:
        clean = _clean_strs(denial, _DENIAL_STR_FIELDS)
        clean["id"] = _check("int", None, denial.get("id")) or 0
        clean["subagent"] = denial.get("subagent") is True
        out["denials"].append(clean)
    return out


def validate_line(line) -> dict:
    """Parse and normalise one received export line; LineRejected(reason)
    for anything off. Only whitelisted fields of checked types survive."""
    if isinstance(line, str):
        line = line.encode()
    if len(line) > MAX_LINE_BYTES:
        raise LineRejected("too large")
    try:
        data = json.loads(line)
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError: a deeply nested line ("[" * 200000).
        raise LineRejected("not json")
    if not isinstance(data, dict):
        raise LineRejected("not an object")
    if data.get("v") != PROTOCOL_VERSION:
        raise LineRejected("incompatible")
    machine = data.get("machine")
    if not isinstance(machine, dict) or not valid_id(machine.get("id")):
        raise LineRejected("machine")
    generated = data.get("generated_at")
    if parse_ts(generated) is None:
        raise LineRejected("generated_at")
    sessions = data.get("sessions")
    if not isinstance(sessions, list):
        raise LineRejected("sessions")
    if len(sessions) > MAX_SESSIONS:
        raise LineRejected("too many sessions", sessions=len(sessions))
    # Absent from older peers; anything that is not a valid host is dropped.
    advertised = data.get("advertised_address")
    pq, pq_invalid = _clean_pq_offer(data.get("pq"))
    return {
        "machine": {"id": machine["id"], "name": clean_name(machine.get("name"))},
        "advertised_address": advertised if valid_host(advertised) else None,
        "pq": pq,
        "pq_invalid": pq_invalid,
        # False from an AgentBoard (or a gate process) older than this field.
        "pq_present": isinstance(data.get("pq"), dict),
        "generated_at": generated,
        "share": data.get("share") if data.get("share") in SHARE_LEVELS else None,
        "sessions": _unique_sessions(_clean_session(s) for s in sessions),
    }


def _clean_pq_offer(raw) -> tuple:
    """({key, host_key, old_key_windows}, names of the malformed keys) of a
    received line's `pq`: each key by the validator a pairing code goes
    through, else None. A bad one never rejects the line."""
    given = raw if isinstance(raw, dict) else {}
    out, invalid = {}, []
    for name in ("key", "host_key"):
        value = given.get(name)
        out[name] = value if valid_pq_key(value) else None
        if value is not None and out[name] is None:
            invalid.append(name)
    count = given.get("old_key_windows")
    out["old_key_windows"] = count if type(count) is int and 0 <= count <= 1000 else None
    return out, invalid


def _unique_sessions(sessions) -> list:
    """The first of each tool:session_id pair; a repeat would give the app
    two rows with one id."""
    out, seen = [], set()
    for session in sessions:
        key = (session["tool"], session["session_id"])
        if key not in seen:
            seen.add(key)
            out.append(session)
    return out


# -- merge (snapshot side; local files only) ----------------------------------------------

_LOCAL_DEFAULTS = {
    "cwd": None, "first_prompt": None, "last_prompt": None, "last_assistant": None,
    "status_text": None, "model": None, "context_tokens": None, "context_at": None,
    "permission_mode": None, "tmux_session": None, "title_source": None, "project": None,
    "branch": None, "notes_count": 0, "denials_count": 0, "desktop": False, "tmux": False,
    "entrypoint": None, "links": [], "notes": [], "denials": [], "interactive": True,
    "alive": False, "resume_command": None, "auto_done": False, "remote_control_url": None,
    "turn_ends_background_wait": False,
}


def remote_entries(config, now, home=None) -> tuple:
    """(entries, peers) for build_snapshot: each configured peer's cached
    sessions as snapshot entries, and the top-level peers list. Reads local
    files only; never a socket or a process."""
    from . import peer_windows
    entries, peers = [], []
    cutoff = now - timedelta(days=stale_days(config))
    for peer in configured_peers(config):
        cache = read_cache(peer["id"], home)
        status, last_seen = peer_status(cache, now)
        received = parse_ts((cache or {}).get("received_at"))
        sessions = []
        if cache and received is not None and received >= cutoff:
            sessions = [s for s in cache.get("sessions") or [] if isinstance(s, dict)]
        elif cache and received is not None:
            status = "expired"
        elif cache and status not in ("incompatible", "error"):
            # Never reached (peer-sync writes a cache on the first failed
            # try, the normal middle of pairing), not one that expired.
            status = "never"
        stale = status != "online"
        machine = {"id": peer["id"], "name": display_name(peer, cache)}
        count = 0
        for raw in sessions:
            tool, session_id = raw.get("tool"), raw.get("session_id")
            if tool not in _TOOLS or not isinstance(session_id, str):
                continue
            entry = dict(_LOCAL_DEFAULTS)
            entry.update({k: v for k, v in raw.items() if v is not None or k not in _LOCAL_DEFAULTS})
            entry["key"] = f"{tool}:{session_id}@{peer['id']}"
            entry["machine"] = machine
            entry["stale"] = stale
            entry["can_focus"] = entry.get("remote_open") is not None
            entry["resume_command"] = None
            entry.setdefault("triage", {"status": "open", "until": None, "note": None})
            entry["title"] = entry.get("title") or entry.get("project") or session_id
            entries.append(entry)
            count += 1
        suggested = (cache or {}).get("suggested_address")
        if not valid_host(suggested) or any(same_host(suggested, known) for known in
                                            (peer["host"], peer.get("dismissed_address"))):
            suggested = None
        error_kind = (cache or {}).get("error_kind")
        peers.append({
            "id": peer["id"],
            "name": machine["name"],
            "own_name": own_name(peer, cache),
            "alias": peer["alias"],
            "host": peer["host"],
            "status": status,
            "last_seen_at": last_seen,
            "error": (cache or {}).get("error") if isinstance((cache or {}).get("error"), str) else None,
            "error_kind": error_kind if error_kind in ERROR_KINDS else None,
            "suggested_address": suggested,
            "session_count": count,
            "allow_open": peer["allow_open"],
            "clock_skew_secs": (cache or {}).get("clock_skew_secs")
            if isinstance((cache or {}).get("clock_skew_secs"), (int, float)) else None,
            "old_windows": peer_windows.clean_windows((cache or {}).get("old_windows")),
        })
    return entries, peers
