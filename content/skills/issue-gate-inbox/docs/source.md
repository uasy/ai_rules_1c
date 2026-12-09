# Source and maintenance

The Python client is imported unchanged from the `issue-gate-inbox` skill of the issue gateway:

- [Project overview](https://gitlab.cmptm.ru/it/issue_gate/-/blob/main/README.md)
- [Developer inbox procedure](https://gitlab.cmptm.ru/it/issue_gate/-/blob/main/doc/gate-inbox.md)
- [Original skill](https://gitlab.cmptm.ru/it/issue_gate/-/blob/main/.agents/skills/issue-gate-inbox/SKILL.md)
- [Original client](https://gitlab.cmptm.ru/it/issue_gate/-/blob/main/.agents/skills/issue-gate-inbox/scripts/inbox.py)

The local skill text is in English and uses the active adapter's install paths. It preserves
user approval for every remote write and adds explicit untrusted-input handling, configuration
safety, scope filtering, partial-write recovery and the distinction between triage and creating
a defect issue. The Python client is maintained as an external import, not as a second GitLab
implementation. Compare upstream content before updating; review changes before execution.

No project URL, project ID or token is embedded in the client. The documentation URLs above are
provenance, not runtime defaults. Resolve runtime settings only from the target project.
