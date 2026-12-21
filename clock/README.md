# KAIROS clock

The external task checks KAIROS before writing a single Madrid date and hour (YYYY-MM-DD 13 or YYYY-MM-DD 15) to clock/tick.txt on kairos-clock. This public marker contains no trip data. A push to that branch dispatches daily_report.yml on main. The probe marker only triggers a no-op. Do not put credentials in the marker. Manual dispatch of clock.yml on main only tests dispatch.

The existing scheduled runs remain a fallback. All live requests use the same main workflow with delivery, single-batch and quota checks. Disable the external task's writes before switching clocks.

## Optional standalone Cloudflare Worker

Run node test.mjs from this folder. Use a Workers Free account. Use a fine-grained GitHub token restricted to this repository with Actions write. Never paste the token into chat or source. With Wrangler authenticated, run npx wrangler secret put GITHUB_DISPATCH_TOKEN followed by npx wrangler deploy from this folder. Verify the scheduled events and the main workflow runs. The Worker has no public HTTP endpoint and filters UTC times for daylight saving in Madrid. Both slots dispatch to the same guarded workflow. The second slot can skip collection and delivery when already complete. Remove the trigger and revoke its token to retire the Worker.
