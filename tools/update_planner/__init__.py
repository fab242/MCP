"""Read-only update planner (U2b-2).

Answers one question per project: is there a signed release, does it match the
owner pin kept in the bridge, and how does it relate to the live state? It never
installs, never grants permission (``deployment_authorized`` is always false) and
never holds HA, Docker or GitHub write credentials. Evidence supplied by the
caller (HA observations) is reported as unauthenticated.
"""
