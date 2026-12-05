# SaneFax v0.12 test release
Fresh installation on Issabel 5 / EL8 with Asterisk fax capabilities. Persian RTL two-menu UI, XLSX report with summary/chart and filtered history, document/transfer page counts, queue diagnostics, prefix, IVR profiles and scoped API. Fresh install includes legacy scanner and pre-install software tests. Outbound disabled by default; configure exact destination allowlist and prefix. Inbound must be explicitly routed to sanefax-rx,s,1 or existing virtual fax imported read-only. Real fax tests not performed. Direct trunk/HylaFAX sending, automatic IVR discovery, full RBAC, external notifications, parser sandboxing and verified retry after failed calls are pending.

0.12.1 installer compatibility: dependency detection by command, optional PDF metadata tool, nonempty password policy. Missing mandatory packages still need a working trusted package source.

0.13: fix nested Issabel archive paths, map observed done/failed/killed statuses, repair prior records, numeric modem identifiers, per-user PDF view requests and direct links. No spool permission changes. PDF metadata fallback via pypdf. Issabel status authoritative for its archived records; transferred pages still unknown unless engine reports them. Existing duplicate spool records are not deleted.

0.14: simplify inbox, success-only sent, failure/cancelled tab, reversible panel-only trash, consistent detail layout, localized send validation. No deletion of original Issabel documents. Live browser/PBX validation pending.

0.15: sending enabled by default for authenticated authorized users; legacy destination allowlist and enabled flag no longer gate web/API/worker. Numeric validation and prefix retained. Existing queued jobs may dispatch after upgrade; inspect or cancel unwanted queued jobs first. Previously denied jobs remain failed until explicit retry. PBX from-internal routes determine reachable numbers; this is not per-user PBX class-of-service enforcement.

0.16: shared navigation and refreshed CSS, preserve list filters on hide/restore/cancel/retry, optional admin-configured Bale text/PDF notifications for newly received fax, manual PDF send. Existing records are baselined on config save. No automatic retry of uncertain Bale deliveries. Token stored in protected SQLite settings, not encrypted at rest. Test endpoint uses fixed TLS host; live Bale not verified. Legacy timer triggers notifications every two minutes.

0.17: restore visible gradient workspace and summary cards on all fax lists; shared hero and card hierarchy in settings/account/detail; PDF structural validation via pypdf with header detection within first 1024 bytes; rejects encrypted and invalid PDFs. Real browser and live fax acceptance pending.

0.17.1: fix over-escaped PDF regex and TIFF signatures; retain real upload regression and add direct signature checks.

0.18: image/TIFF and UTF-8 text inputs normalize to A4 PDF via Pillow; typed Persian/English text uses RAQM and DejaVu Sans. GIF/ICO use first image, multipage TIFF up to 20 frames. Office files not supported. Font and RAQM required for text mode. Existing PDF path unchanged. Live fax validation pending.

0.19: discover DejaVu Sans in system font directories; explicit font prerequisite before tests, display programmed IVR route and active/unknown queue count, Persian diagnostic hints. Does not infer real DTMF delivery or resolve outstanding callfiles. Existing active-job upgrade guard remains.

0.21 experimental: bounded ToneScan before configured IVR digit and after digit, direct SendFAX for direct destinations, learn observed IVR wait from successful delivery, stage/hangup AGI, callfile archive, scoped cancellation requests. Unknown result never auto-retried. Old active jobs lack exact identifier. Live PBX testing pending. Explicit post-wait override not yet honored by smart mode; no AI digit discovery.

0.22: authenticated same-origin five-second polling updates only live regions (counts, filtered list, document state, viewing history, technical detail). Pauses while hidden, modal open, input/action focused or action menu open. Network error backoff and visible connection indicator. CSP allows same-origin script/connect only. No actual browser automation validation yet.

0.23 EXPERIMENTAL HylaFAX-only dispatch: uses version-compatible private .hylarc JobFmt, durable submission intent, exact tag lookup, single dial/try, conservative cancellation. Native SaneFax SendFAX/ReceiveFAX contexts disabled; use existing Issabel virtual fax for reception. No automatic IVR audio classification or verified modem pause duration. No live submission tested. Existing Issabel archive import can duplicate HylaFAX history until authoritative cross-reference is implemented. Unknown jobs block new submissions pending operator reconciliation. Old worker stays stopped on rollback.

## 0.24 experimental adaptive modem selection
Read-only bounded HylaFAX transfer-log observations matched by exact tag, job ID and dial string. New explicit submissions prefer an idle alternate modem after T1 failure or a previously successful idle modem. No automatic retry, no native SendFAX, no global modem or trunk changes. Missing read permissions degrade to default modem. CONNECT is not SIP answer; no live audio, adaptive IVR or per-job T1 control implemented. Validate log access on target before relying on observations.

## 0.25 adaptive speed
The per-job sendfax -B maximum rate is reduced only following observed training failures; T1 failures do not imply a high-speed training problem. Explicit new submissions only, one dial. No live audio interception, adaptive IVR or live T1 adjustment implemented. Existing fixed comma sequence preserved. Validate -B support and permissions on target.

## 0.26 experimental isolated live route
Disabled by default; existing dial strings stay unchanged. Smart routing requires both verified IAX peers 6100 and 6102 to use context sanefax-modems, a root-owned /etc/sanefax-smart.enabled flag, installed ToneScan, WaitForSilence and TONE_DETECT. No installer changes peer/trunk configuration. Reserved 88997 + 12 digits is consumed exactly once by AGI for a dispatching job, expires after ten minutes; the modem context rejects invalid tokens. Uses Local/from-internal, preserving normal routes but not yet verified caller-ID/COS/recording behavior. Direct path uses passive CED candidate counting; IVR path uses bounded voice detection and silence then supplied DTMF, aborts on ambiguous detection, no ASR or menu semantics. Answer timeout adapts from successful CONNECT observations; does not change T.30 T1. Requires live test before enabling; no automatic retry. To revert remove flag and restore peer contexts to original values after active jobs finish.

## 0.27 web controls
Admin-only CSRF-protected settings for live route request, adaptive speed and modem. Root readiness remains separate; no web root privileges. Worker publishes readiness and transfer log readability. Live mode default off; if requested without readiness, fails before submission. No T.30 timer control. Existing protected logs may require a least-privilege collector; no automatic ACL widening.

## 0.28
Admin-only web update requests use a fixed root-owned systemd timer helper. It independently verifies main commit SHA and passing check.yml run, refuses active/queued/unknown jobs, and runs the pinned updater. No arbitrary URL, command or ref accepted from web. This trusts repository maintainers and CI; not signed release verification. First install via CLI. UI saved request and operational status separated, real switches, native fax section removed. Live route still needs manual preparation.

## 0.29
Admin-only infrastructure check/prepare/disable requests handled by fixed root helper. Specific Persian predispatch diagnosis. Preparation refuses active/queued/unknown jobs or active PBX channels, checks fixed peer identities, backs up custom overrides, reloads IAX only when necessary, verifies prerequisites and grants read-only ACL on transfer log. No generic root commands. Session-log ACL automation and live PBX validation remain outstanding. Disabling restores normal submission without removing the peer context. Existing test environment uses peers 6100/6102 only.

## 0.30 update center
Stale install request redirects with explanatory flash instead of HTTP 409. Installed and candidate version displayed separately. Live region includes action controls. Root updater reports real phase boundaries from script output; no simulated percentages. VERSION metadata is fetched at the candidate SHA. Existing CI gating retained. Live server update remains to be verified.

## 0.31
Reserved token route in from-internal-custom; AGI still requires authenticated modem channel and one-time database token. Actual IAX user default context checked before dispatch; no additional IAX overrides. Ordinary route fallback only before external submission. Unclaimed token failure distinguished from busy. Verify actual dialplan resolution and live fax after upgrade. Existing peer overrides are not automatically removed.

## 0.32
Independent update fragment polling every two seconds with asynchronous CSRF-protected requests; no full-page refresh needed. During web restart polling waits for reconnect. Fax timeline uses recorded events and bounded matched session log evidence; root helper grants read-only access to matched SaneFax sessions and worker backfills historical observations. No changes to fax negotiation or codecs. Live browser/EL8 validation pending.

## 0.33
Manual resend from terminal outgoing SaneFax document, prefilled editable form and explicit confirmation. Copies original document into independent job with parent/child audit relation. Same nonce is idempotent; active child and unknown outcome block repeat. Partial failed transfers blocked. No automatic redial.

## 0.34
Explicit configured IVR route is authoritative: validated stored pre/post waits passed by one-time AGI to Dial U; no ToneScan or silence gate before DTMF. Passive CED candidate counter retained. Unsupported smart digit syntax falls back to ordinary HylaFAX before durable submission. Historic scan timeout without DTMF/handoff shown as internal IVR stop, not confirmed remote busy. No automatic redial; no native SendFAX. Static dialplan regression added; live PBX test still required.

## 0.35
Bulk select all visible eligible documents or selected rows; transactional scoped trash/restore, no physical destruction or active-job deletion. Selection survives by pausing list replacement. Unified protocol evidence cards, merged timestamp timeline, collapsed raw route events. Explicit HylaFAX trace parser for T.30 frame labels, logged tones and negotiated speed/ECM; unknown evidence remains unknown. Historical session reports reprocessed. No RTP measurement, waveform decoder, or live two-direction media capture yet; those require separately validated collection. CSS refinements across existing screens; live browser review pending.

## 0.36
Discover virtual fax extension IDs from Issabel fax table and match incoming fax_destiny_id to extension. Existing historical receipts backfilled on sync. Admin-only default, shared membership, scoped list/detail/download/report/API, incoming box filter, admin editable public number and label. Read-only static IVR/ext-did candidate listing; dynamic routes not automatically assigned. Members can perform ordinary document operations including reversible trash; fine-grained permissions and per-unit Bale notifications not yet implemented. No external automatic IVR exploration or independent waveform/RTP decoding in this release.

## 0.37
Event-triggered updater using systemd.path fixed request markers, timer retained for maintenance. Explicit requests prioritized. Immediate client feedback, separate POST/poll locks, half-second status polling, no ignored click during status fetch. Server blocks duplicate running/pending requests and refuses install if checked candidate changed. No privilege elevation in browser. Web restart temporarily interrupts status fetch; actual deployment testing required.

0.37.1: Correct Python quoting of protocol report migration filter using SQL parameter binding.

## 0.38
Decode bounded Class 1 HDLC trace subset from actual supplied Job 19 (NSF/CSI/DIS/TSI/DCS/CFR/MCF/PPS/DCN), validate frame shape and modem OK; extract receiver capabilities, training, modulation and page events. TCF inferred from explicit successful training, not independently decoded waveform. Correct SEND recv MCF direction. Backfill reports v3. On new submission, cap rate to last successful peer's explicit REMOTE best rate only if DIS is observed and adaptive speed enabled. No change to ECM, trunk or native SendFAX; no automatic redial. Independent waveform and RTP metrics still not implemented.

## 0.39
Evidence-driven Persian root cause card before timeline: success, uncertain result, partial transfer, policy/document/local route, IVR, pre-DIS T1, training, ECM, missing MCF, modem, busy/no answer, route and carrier errors. Historical comparison of exact dial and alternate modems plus successful other destinations in a bounded seven-day window; only aggregate counts shown, not other users' document data. Clearly distinguishes observed stage from suspected location, no assertion of server health without live evidence. No automatic resend or new media capture. Existing adaptive policy unchanged.
