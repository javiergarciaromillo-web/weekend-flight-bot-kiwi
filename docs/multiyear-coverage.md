# NCIA holiday cohorts and bounded coverage recovery

- Add or update a full NCIA The Hague annual calendar in
  `config/ncia_holidays.json` only from a confirmed office calendar. Add a source
  reference and use stable event IDs (e.g. `easter` across years). Leave the year
  absent until verified. A date outside a confirmed year is not evidence that
  it is a normal weekend. Existing collection still runs using standard timing
  rules; such dates are excluded from holiday/normal learning.
- Compare the same named holiday(s), outbound/return weekday pattern, length
  of stay and lead-time bucket, even across years if dates shift. Ordinary
  weekends prefer neighbouring travel months. A fallback to other months is
  labelled in the report. One weekend counts once, and no booking-time
  recommendation is made until the existing maturity gate is met.
- Keep observed fares and decisions partitioned by fare basket/filter version.
  If airport, permitted airline, schedule or fare/product policy changes,
  review and bump `FILTER_VERSION` in the same patch. Never rewrite historical
  observations or mix versions to reach a minimum sample. Named holiday
  classification alone does not change the currently configured fare rules.
- Each run exports up to eight distinct failed/partial/denied legs from open
  stays whose decision deadline is due within 14 days. The queue is sorted by
  deadline and does not increase Google queries. No source is called by this
  patch; an authorized fare provider can consume the queue later. Do not treat
  queued or third-party-unverified entries as prices or trigger purchase alerts.
- After deployment, compare two consecutive reports and the website: the
  covered dates and historical quotes should remain; the independent-check
  queue should exclude healthy or covered legs and remain empty if only distant
  failures occurred. Do not resend a daily report merely to validate the patch.
