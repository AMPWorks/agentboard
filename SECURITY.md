# Security

Please report a vulnerability privately, not in a public issue: on GitHub, open this repository's
**Security** tab and choose **Report a vulnerability**
([direct link](https://github.com/AMPWorks/agentboard/security/advisories/new)). Say what an attacker
could do, the steps to reproduce it, and the version from gear menu → **About AgentBoard**.

Reports about [paired Macs](docs/REFERENCE.md#machines-peer-sync) matter most: pairing lets
another Mac connect over ssh, and by default open sessions here with shell access as you. The hooks,
which run on every session event, come next.

Fixes go into the newest release only; upgrade by pulling and running `scripts/install.sh` again.
