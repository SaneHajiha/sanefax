# Experimental only
Install on a snapshot-backed EL8 test PBX. Configure inbound custom destination sanefax-rx,s,1 manually. Outbound disabled by default; admin can enable exact permitted numbers. Firewall unchanged. No production acceptance, no automatic rollback, no multi-mailbox, no notification, no recovery of unknown jobs yet.

For v0.4 use admin panel to configure exact allowed numbers and mailbox DID ownership. No manual outbound flag required. Backup script creates private archive; run during maintenance, not during active calls.
