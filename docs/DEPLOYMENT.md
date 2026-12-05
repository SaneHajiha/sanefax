# Experimental only
Install on a snapshot-backed EL8 test PBX. Configure inbound custom destination sanefax-rx,s,1 manually. Outbound disabled by default; admin can enable exact permitted numbers. Firewall unchanged. No production acceptance, no automatic rollback, no multi-mailbox, no notification, no recovery of unknown jobs yet.

For v0.4 use admin panel to configure exact allowed numbers and mailbox DID ownership. No manual outbound flag required. Backup script creates private archive; run during maintenance, not during active calls.

Fresh install 0.12: requires EL8, Issabel, Asterisk SendFAX/ReceiveFAX/SendDTMF and SpanDSP. Run pinned install.sh as root. Configure outbound allowlist and prefix, enable sending, test one known fax. For native inbound create Custom Destination sanefax-rx,s,1 and assign only a dedicated test DID. Existing virtual fax routes remain untouched. Check systemctl status sanefax-web sanefax-worker sanefax-legacy.timer; journalctl -u sanefax-worker -n 100. Do not retry unknown delivery without evidence. Export XLSX from filtered history.

0.12.1: existing executable dependencies are reused even with no enabled RPM repositories. Missing mandatory packages are reported before installation. Optional pdfinfo is not a blocker. Passwords may be any nonempty value; use a strong password in production. No repositories are automatically enabled or rewritten.

0.15 supersedes prior outbound allowlist instructions. Check queue before upgrade: queued jobs will become eligible immediately. Failed jobs are not automatically retried. Restrict access to trusted users and review PBX toll routes.

0.16 Bale: use an authorized private chat or group, add the bot, obtain token and numeric chat ID, select text or PDF, test. PDF transfer discloses confidential document to an external provider; opt in only with authorization. Token is in SQLite backups; protect them. No historical automatic delivery. Unconfirmed delivery is not retried automatically.

Text mode requires DejaVu Sans (EL8 package dejavu-sans-fonts) and Pillow RAQM support. If font absent, install from a trusted enabled RPM repository manually; no repo changes made by updater. Image mode supports JPEG, PNG, BMP, WebP, GIF, ICO and TIFF. Limits: 25 million pixels/frame, 20 TIFF pages, 12000 text characters. DOCX/XLSX/HEIC not supported.
