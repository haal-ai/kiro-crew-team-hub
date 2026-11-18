# team-hub Kiro Crew app — backend package.
#
# TRUST-BOUNDARY RULE (non-negotiable):
#   A Kiro Crew app's Python runs IN-PROCESS with full gateway privilege and is
#   UNSANDBOXED. The Backbone AI engine (.apm/hooks/engine) must therefore NEVER be
#   imported into this app process. Every engine / pack-install invocation in this
#   package goes through subprocess (`python -m engine ...`, `scripts/*.sh`,
#   `scripts/pack_install_helper.py`) so the heavy engine code stays a per-repo
#   install the app shells out to.
#
# CI check (see app/README.md): `grep -RnE '^\s*(import|from)\s+engine' app/` MUST be 0.
