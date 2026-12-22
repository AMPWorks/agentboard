// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// A window this Mac opened on a paired Mac that still uses an old ssh key
/// (a snapshot peer's `old_windows`).
struct OldWindow: Codable, Sendable, Equatable {
    /// `attach` or `resume`.
    var verb: String
    var tool: String
    var sessionId: String
    var pid: Int
    var started: String

    enum CodingKeys: String, CodingKey {
        case verb, tool, pid, started
        case sessionId = "session_id"
    }
}

/// How far one of a paired Mac's two post-quantum keys (its login key, its
/// ssh host key) has come (`peers list`).
struct PeerKeyHalf: Codable, Sendable, Equatable {
    /// `none`, `pending`, `active`, `cleanup`, `unusable` or `unknown`.
    var state: String = "none"
    /// `code` (pasted) or `sync` (switched automatically).
    var source: String?
    var at: String?
    var fingerprint: String?
    /// Why the last try of a pending host key failed.
    var trialError: String?

    enum CodingKeys: String, CodingKey {
        case state, source, at, fingerprint
        case trialError = "trial_error"
    }

    init(state: String = "none", source: String? = nil, at: String? = nil,
         fingerprint: String? = nil, trialError: String? = nil) {
        self.state = state
        self.source = source
        self.at = at
        self.fingerprint = fingerprint
        self.trialError = trialError
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        state = ((try? c.decodeIfPresent(String.self, forKey: .state)) ?? nil) ?? "none"
        source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? nil
        at = (try? c.decodeIfPresent(String.self, forKey: .at)) ?? nil
        fingerprint = (try? c.decodeIfPresent(String.self, forKey: .fingerprint)) ?? nil
        trialError = (try? c.decodeIfPresent(String.self, forKey: .trialError)) ?? nil
    }
}

/// A paired Mac's post-quantum keys (`peers list`, `pq`).
struct PeerKeys: Codable, Sendable, Equatable {
    var key = PeerKeyHalf()
    var hostKey = PeerKeyHalf()
    /// Which keys its last line offered.
    var offered: [String: Bool] = [:]
    /// Offered keys that were not stored: another one is stored already, or
    /// another Mac has that key.
    var conflict: [String] = []
    var refused: [String] = []

    enum CodingKeys: String, CodingKey {
        case key, offered, conflict, refused
        case hostKey = "host_key"
    }

    init(key: PeerKeyHalf = PeerKeyHalf(), hostKey: PeerKeyHalf = PeerKeyHalf(),
         offered: [String: Bool] = [:], conflict: [String] = [], refused: [String] = []) {
        self.key = key
        self.hostKey = hostKey
        self.offered = offered
        self.conflict = conflict
        self.refused = refused
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = ((try? c.decodeIfPresent(PeerKeyHalf.self, forKey: .key)) ?? nil) ?? PeerKeyHalf()
        hostKey = ((try? c.decodeIfPresent(PeerKeyHalf.self, forKey: .hostKey)) ?? nil) ?? PeerKeyHalf()
        offered = ((try? c.decodeIfPresent([String: Bool].self, forKey: .offered)) ?? nil) ?? [:]
        conflict = ((try? c.decodeIfPresent([String].self, forKey: .conflict)) ?? nil) ?? []
        refused = ((try? c.decodeIfPresent([String].self, forKey: .refused)) ?? nil) ?? []
    }
}

/// This Mac's own post-quantum keys (`peers list`, top-level `pq`).
struct OwnKeys: Decodable, Sendable, Equatable {
    /// Whether this Mac's OpenSSH has the key type; nil when it couldn't be checked.
    var capable: Bool?
    var key: Bool
    /// `ok`, `missing`, `experimental`, `invalid`, `not_served` or `unknown`.
    var hostKey: String
    var keyFingerprint: String?
    var hostKeyFingerprint: String?

    enum CodingKeys: String, CodingKey {
        case capable, key
        case hostKey = "host_key"
        case keyFingerprint = "key_fingerprint"
        case hostKeyFingerprint = "host_key_fingerprint"
    }

    init(capable: Bool?, key: Bool = false, hostKey: String = "unknown",
         keyFingerprint: String? = nil, hostKeyFingerprint: String? = nil) {
        self.capable = capable
        self.key = key
        self.hostKey = hostKey
        self.keyFingerprint = keyFingerprint
        self.hostKeyFingerprint = hostKeyFingerprint
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        capable = (try? c.decodeIfPresent(Bool.self, forKey: .capable)) ?? nil
        key = ((try? c.decodeIfPresent(Bool.self, forKey: .key)) ?? nil) ?? false
        hostKey = ((try? c.decodeIfPresent(String.self, forKey: .hostKey)) ?? nil) ?? "unknown"
        keyFingerprint = (try? c.decodeIfPresent(String.self, forKey: .keyFingerprint)) ?? nil
        hostKeyFingerprint = (try? c.decodeIfPresent(String.self, forKey: .hostKeyFingerprint)) ?? nil
    }
}

/// The key lines of Settings → Machines, kept out of the views so they are testable.
enum PeerKeysDisplay {
    /// The one line about a paired Mac's keys; nil from an older CLI.
    static func rowText(_ peer: Peer, own: OwnKeys?) -> String? {
        guard let auth = peer.auth, let keys = peer.keys else { return nil }
        let name = peer.name
        let halves = [keys.key, keys.hostKey]
        if !keys.conflict.isEmpty {
            return "\(name) sent a different post-quantum key than the one stored here. If you replaced its keys, copy its pairing code there and add it here again."
        }
        if !keys.refused.isEmpty {
            return "\(name) sent a post-quantum key that is already in use by another Mac or in this Mac's authorized_keys file, so it was not stored. If its AgentBoard data folder was copied from another Mac, move its peer-keys folder to the Trash there, open AgentBoard again and pair again."
        }
        let offers = keys.offered.values.contains(true)
        if own?.capable == false, offers || halves.contains(where: { $0.state == "unusable" }) {
            return "\(name) has post-quantum keys, but this Mac's OpenSSH can't use them yet; update macOS here."
        }
        if keys.key.state == "unusable" {
            return "\(name) has post-quantum keys, but this Mac's ssh server settings don't accept them (PubkeyAcceptedAlgorithms)."
        }
        if halves.contains(where: { $0.state == "cleanup" }) {
            return "\(name)'s new key works, but its old Ed25519 key is still accepted here."
        }
        if keys.key.state == "pending" {
            return "Switching to post-quantum keys: waiting for \(name) to connect with its new key."
        }
        if keys.hostKey.state == "pending" {
            let text = "Switching to post-quantum keys: checking \(name)'s new host key."
            return keys.hostKey.trialError.map { "\(text) The last try failed: \(trialErrorText($0))." } ?? text
        }
        if auth == "pq" {
            let latest = halves.compactMap { $0.at.flatMap(ISO8601DateParsing.date(from:)) }.max()
            let on = latest.map { " on \(dateText($0))" } ?? ""
            return halves.contains(where: { $0.source == "sync" })
                ? "Post-quantum keys. Switched automatically\(on)."
                : "Post-quantum keys. Paired with a code\(on)."
        }
        if auth == "mixed", keys.key.state == "active", keys.hostKey.state == "none" {
            return "\(name) logs in here with a post-quantum key; its host key is still Ed25519 (not post-quantum)."
        }
        if auth == "mixed", keys.hostKey.state == "active", keys.key.state == "none" {
            return "\(name)'s host key is post-quantum; it still logs in here with an Ed25519 key (not post-quantum)."
        }
        return "Ed25519 keys (not post-quantum)"
    }

    static func dateText(_ date: Date) -> String { date.formatted(date: .abbreviated, time: .omitted) }

    private static func trialErrorText(_ kind: String) -> String {
        switch kind {
        case "host_key": return "its ssh offered another host key"
        case "unreachable", "address": return "it was not reachable"
        case "auth": return "it did not accept this Mac's key"
        case "remote_login": return "Remote Login is off there"
        default: return "the connection closed"
        }
    }

    /// "Login key SHA256:…" and "Host key SHA256:…", to compare with what
    /// the other Mac shows for itself.
    static func fingerprints(key: String?, hostKey: String?) -> [String] {
        [key.map { "Post-quantum login key \($0)" }, hostKey.map { "Post-quantum host key \($0)" }].compactMap { $0 }
    }

    /// What is missing for this Mac to use post-quantum keys, else nil.
    static func ownText(_ own: OwnKeys?) -> String? {
        guard let own else { return nil }
        guard let capable = own.capable else {
            return "Couldn't check this Mac's OpenSSH for post-quantum keys; trying again."
        }
        guard capable else { return "This Mac's OpenSSH can't use post-quantum keys yet; update macOS." }
        guard own.key else {
            return "This Mac's post-quantum key couldn't be created; `agentboard logs --grep pq_key` says why."
        }
        let remake = "run `sudo rm -f /etc/ssh/ssh_host_mldsa44_ed25519_key*` and then `sudo ssh-keygen -A` in Terminal."
        switch own.hostKey {
        case "ok": return nil
        case "missing":
            return "This Mac has no post-quantum ssh host key, so other Macs keep checking its Ed25519 one. To make it, run `sudo ssh-keygen -A` in Terminal."
        case "experimental":
            return "This Mac's post-quantum ssh host key is in an old experimental format. To replace it, \(remake)"
        case "invalid":
            return "This Mac's post-quantum ssh host key file is not valid. To replace it, \(remake)"
        case "not_served":
            return "This Mac's ssh server does not use its post-quantum host key. Check the HostKey lines in /etc/ssh/sshd_config."
        default:
            return "Couldn't check this Mac's post-quantum ssh host key; trying again."
        }
    }

    /// The line naming windows open on that Mac that still use the old key.
    static func oldWindowsText(_ peer: Peer, sessions: [Session]) -> String? {
        let windows = peer.oldWindows
        guard !windows.isEmpty else { return nil }
        let one = windows.count == 1
        let titles = OldWindowsPlan.titles(peer, sessions: sessions)
        return "\(windows.count) \(one ? "window" : "windows") open on \(peer.name) still \(one ? "uses" : "use") the old key: \(titles). "
            + "Close \(one ? "it, or close and open it" : "them, or close and open them") again from the board."
            + OldWindowsPlan.resumeNote(windows)
    }
}
