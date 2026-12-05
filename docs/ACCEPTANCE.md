# Release gate
Production release BLOCKED until all required gates pass with evidence.
- Static syntax and application tests: CI required.
- Clean install and rollback on EL8 Issabel 5: not run.
- Asterisk 20 real inbound/outbound fax over G.711 and T.38: not run.
- Busy/no-answer/hangup/reboot/disk-full and no duplicate send: not run.
- Untrusted PDF/TIFF parser isolation and resource limits: incomplete.
- Multiple DID/mailboxes and RBAC, notifications, cover pages, scheduling, backup/restore, upgrade/uninstall: incomplete.
- No production installer announcement until acceptance.
