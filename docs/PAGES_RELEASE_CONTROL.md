# Pages release control

Status: NO-GO for new publication. Issue #4315.

Legacy branch publication was switched to GitHub Actions on 2026-12-02 PT; existing site remained accessible. Do not revert to branch publishing. Do not modify Render release controls.

Before enabling any Pages deployment workflow, inventory all mandatory checks and their trusted workflow identities. Require successful exact-main-SHA security and artifact checks, independent source review, immutable artifact ID and digest verification, and independent environment approval. Reject missing, stale, skipped, neutral, cancelled, failed or ambiguous evidence. Revalidate main and artifact identity after approval. Restrict deployment to main, prohibit self-review and bypass, and pin actions to reviewed immutable commits. Never publish the repository root without verifying the intended Jekyll output and excluding private assets.

Regression requirements: reproduce the December 2 failed-scanner incident; reject wrong SHA, missing matrix job, duplicate/ambiguous evidence, API failure, changed main, artifact mismatch and unauthorized branch. Test successful synthetic evidence without deployment permissions. Preserve current site; rollback only to an independently certified artifact. No live deployment is authorized by this document.

Evidence: https://github.com/dantelrharrell-debug/Nija/issues/4315#issuecomment-7367408753
