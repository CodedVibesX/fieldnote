# Fieldnote

Fieldnote is an independent, fictional work sample for the [GTM Engineer role](https://jobs.ashbyhq.com/qualitate/898778a0-830e-4249-9a9e-1f8bf59d7354).
It routes buyers, avoids duplicate records and respects buyers who opted out.
Every person, company, reply and amount inside the demo is invented. Larry and the linked posting are real.

## Open the demo

Use Python 3.11 or newer. No installs needed. From `fieldnote-v2` run

```sh
python -B server.py --port 4643
```

Open [http://127.0.0.1:4643/](http://127.0.0.1:4643/) in a fresh private window. The server deliberately refuses `localhost`. The browser shares the session cookie across ports on `127.0.0.1` for matching paths.

## Quick tour

On **Tour**, press **Play** beside each proof in order. Wait for each verdict. A CRM write is one logical change to a sales record.

1. **No double entries**. A reply is saved but its confirmation is lost. Retrying adds no write.
2. **Survives a crash**. After a simulated crash, the background job finds the saved reply.
3. **Respects a no**. Late interest cannot restore contact after a buyer opted out.

## Workbench

After the tour, **Open workbench** opens **Sales**. In an empty session, **Create a demo request** opens **Research**.

From **Sales**, choose **New request**. Keep the payments question, select Avery Patel and choose **Price**. Choose **Request demo**. Check Q004’s source, owner and routing reason.

### Try to break it

Start there. For each later row choose **New request**, then **Request demo** with Avery. A webhook simulates an email notification.

| Try these controls in order | What to look for |
| --- | --- |
| **Retry same request**, **Lose the confirmation**, **Retry same reply** | One request and one saved reply. Each retry adds zero writes. |
| **Crash before write**, **Restart job** | Restart saves the missing reply once. |
| **Crash after write**, **Restart job** | Restart confirms the saved reply without another write. |
| **Send one webhook twice**, **Older webhook**, **Record simulated meeting**, **Replay saved meeting · No new booking** | Interest stands. Neither duplicate adds a write. |
| **Uncertain**, **Buyer is not ready** | Review ends. The request returns to Assigned. A meeting stays blocked. |
| **Opt out, then send a late webhook**, **Send a late webhook** | Every request for that email shows Opted out. Late interest adds no write. |

Both crashes show “The background job stopped. Restart it to finish the reply.”

**Older webhook** needs a saved reply it can predate.

### Finish a review

Choose **New request**, select Rowan Bell and choose **Request demo**. Choose **Uncertain**, then **Juniper Capital · Elena Chen**. Elena owns the request, but it stays in review. Choose **Confirm interest**, **Record simulated meeting**, then **Replay saved meeting · No new booking**.

### Follow the writes

Open **Ledger**. Under **Filter by request**, select **Q004 / Avery Patel**. Find **Reply saved** (+1), **Same action again** (+0) and **Buyer opted out** (+0) referencing Q009.

Choose **Show SQL** on each session report.

* **Requests by source** separates current status, meeting history and forecast. For Research newsletter, expect 0 in meeting now, 1 meeting recorded and $0 forecast.
* **Requests that led to meetings** divides recorded meetings by requests for each source.
* **Events and CRM writes** compares actions with saved changes by type.

Choose **Reset**, then **Reset demo** to clear the session.

## What the rules protect

| Case | Expected decision |
| --- | --- |
| Buyer opted out late or after a crash | Every accepted stop blocks new meetings for that email. |
| Messages arrive out of order | Except for stops, the newest send time wins. Once an unclear reply takes effect, only a reviewer can clear it. Arrival order can therefore matter. |
| Unclear reply after a recorded meeting | **Confirm interest** restores the existing meeting and forecast without another booking. |
| Buyer already opted out | Repeat stops add +0. Their ledger entries and later requests identify where the buyer first opted out. |
| Same delivery ID | An identical event adds zero writes. Reuse for a different request, reply kind or send time is refused. |
| Unclear account and reply | Choosing an account leaves the reply for human review. |
| Buyer opted out after a meeting | **In meeting now** and **Forecast** exclude it. **Meetings recorded** and conversion retain it. |

## How it was checked

Independent reviewers found that the first build allowed a meeting after a delayed stop. Regression tests in `test_recovery.py` include

* `test_delayed_stop_blocks_meeting_in_both_arrival_orders`
* `test_duplicate_then_opt_out_take_priority_over_stale_after_recovery`
* `test_newer_source_time_holds_uncertain_reply_or_suppresses_stop`
* `test_older_source_time_stays_stale_even_when_above_processing_tick`
* `test_later_webhook_matches_normal_path_at_both_crash_points`
* `test_reused_delivery_conflicts_then_fresh_stop_blocks_meeting`
* `test_uncertainty_survives_account_choice_before_or_after_interest`
* `test_choose_account_then_decide_then_meet_once_each`
* `test_recruiter_meeting_retry_then_opt_out_keeps_conversion_clears_forecast`
* `test_reply_retry_is_visible_and_sibling_gets_opt_out_reason`

From the same folder, run

```sh
python -B -m unittest
python -B replay.py
```

All 70 tests passed locally. All 19 replay rows showed **yes**.

## Design and limits

On restart the background job checks outbox keys against the simulated CRM store and saves missing writes. SQLite calculates the reports.

While the background job is down, the demo refuses messages and queues nothing. Send any missed stop again after restart. A real system must queue it.

You cannot change a reviewer’s decision. Confirming interest can allow a meeting without an interested message.

Per request, messages with the same meaning count once. Crashes are simulated inside one process. Restarting the server erases everything. No real CRM, provider webhooks or messages were used. Phones were emulated. No real customer used the demo.

Larry directed AI coding agents to build this.
