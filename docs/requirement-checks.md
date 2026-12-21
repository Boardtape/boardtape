<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# PRD-0001: each requirement and its check

This is every requirement of [PRD-0001](prd/0001-phase1-v0.1.md) and the success criteria S1 to S6, each with the check that proves it: a test, or a manual release check where the PRD makes that the method ([section 11](prd/0001-phase1-v0.1.md#11-acceptance-and-release)). A requirement is done when its check exists and passes, not when its code is merged ([Traceability](process.md#traceability)). S5 and the release's exit criteria are shown by this list ([implementation plan](plans/phase1-implementation-plan.md#m7-settings-and-diagnostics), work package 7.19).

It is engineering's document, and it changes nothing in the PRD. Where a requirement looks wrong or untestable, raise a [change request](process.md#changing-an-approved-document); do not change the requirement here.

## How it is checked

`scripts/check_requirements.py` runs in CI's `lint` job, on every pull request, prose-only ones included. It fails when:

- a requirement of the PRD has no row here, or a row names no requirement of the PRD (a withdrawn requirement needs none);
- a row's priority is not the PRD's;
- a row has no check, or a check it names does not exist: a test file, a test in it, a CI job, a release check or a work package.

A check is one of these, one per line of the *Checks* cell:

| Check | Means |
|---|---|
| `` `path::name` `` | A test: in Python, a test function, a class, or `Class::method`; in TypeScript or JavaScript, the exact title of a `test(...)`, `it(...)` or `describe(...)` call. A path alone is a whole test file. Test files are server and SDK tests under `packages/*/tests/`, the SDK's contract suites in `packages/sdk/src/boardtape_sdk/testing/`, the UI's component tests `web/src/**/*.test.ts(x)`, the browser tests in `e2e/tests/` and the bookmarklet's in `clients/bookmarklet/test/`. |
| `` `.github/workflows/<file>.yml#<job>` `` | A CI job. |
| release check *N* | One of the manual release checks of [PRD section 11.2](prd/0001-phase1-v0.1.md#112-manual-release-checks), recorded when the release is checked (work package 8.2). |
| work package *X.Y* | No check exists yet; that work package of the [implementation plan](plans/phase1-implementation-plan.md) brings it. |

*Note* says when a check proves only part of a requirement, and what is not yet checked.

At a milestone's exit, `python3 scripts/check_requirements.py --exit M7` also fails on a **Must** that has neither a test, a CI job nor a release check and names no work package of a later milestone, and on a row of any priority whose *Note* starts with "Partly" and that names no work package, so that a known gap cannot pass an exit unseen. It runs at M7's exit, and with `--exit M8` before the release candidate. Without `--exit`, the script lists the **Must** requirements that still wait on a work package, and the partly checked rows with none.

## Keeping it up to date

- A pull request that renames, moves or removes a test named here changes its row in the same pull request; CI fails until it does.
- A pull request that delivers a work package named here replaces the work package with the tests it adds.
- A new revision of the PRD that adds a requirement adds its row, or CI fails.

## 3. Success criteria

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| S1 | Success criterion | `e2e/tests/s1-setup-and-sign-in.spec.ts::a fresh instance is set up and opens on the empty Archive, signed in`<br>release check 6<br>`.github/workflows/ci.yml#docker` |  |
| S2 | Success criterion | `e2e/tests/s2-url-to-published-file.spec.ts::a pasted URL becomes a published .m4a with tags and artwork, and the player is notified, after one confirmation`<br>`.github/workflows/ci.yml#compose`<br>release check 1 |  |
| S3 | Success criterion | `e2e/tests/s3-tracklist-to-chapters.spec.ts::S3: a bookmarklet export for a published recording gives it chapters and a CUE sidecar after one confirmation, and its cover is not rewritten`<br>release check 2 | The browser test runs against a native server; the Compose smoke test does not run it, and release check 2 covers real browsers. |
| S4 | Success criterion | `packages/server/tests/test_pipeline_faults.py::test_a_server_killed_at_any_point_restarts_to_the_same_published_result`<br>`packages/server/tests/test_pipeline_faults.py::test_a_server_killed_around_a_republish_s_move_restarts_to_the_same_published_result` |  |
| S5 | Success criterion | `.github/workflows/ci.yml#lint`<br>`packages/server/tests/test_check_requirements.py::test_the_real_list_names_every_requirement_and_every_check_exists`<br>work package 8.7 | Partly: this list and its check in the lint job; the release's exit criteria (section 11.3) are checked at the release (8.7). `--exit M7` runs at M7's exit and `--exit M8` before the release candidate (product owner, 2026-12-21). |
| S6 | Success criterion | release check 8<br>work package 7.9 |  |

## 8. The pipeline

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| PIPE-1 | Must | `packages/server/tests/test_performances_api.py::test_a_performance_that_needs_attention_links_to_its_latest_failed_job`<br>`web/src/routes/archive/ArchiveScreen.test.tsx::a performance held by a cancel names the step as cancelled, in the list and on its page (PIPE-1)`<br>`packages/server/tests/test_pipeline.py::test_a_cancelled_waiting_step_holds_after_the_step_before_it_succeeds` |  |
| PIPE-2 | Must | `packages/server/tests/test_pipeline.py::test_a_failed_step_needs_attention_and_its_retry_resumes_there`<br>`packages/server/tests/test_notify.py::test_a_failing_player_leaves_its_publications_published`<br>`packages/server/tests/test_pipeline_faults.py::test_a_server_killed_in_the_notify_job_s_last_attempt_fails_the_job_alone` |  |
| PIPE-3 | Must | `packages/server/tests/test_pipeline.py::test_adding_the_same_item_twice_returns_the_same_performance_and_jobs`<br>`packages/server/tests/test_ingest_api.py::test_confirming_adds_the_item_once`<br>`packages/server/tests/test_schema.py::test_same_source_item_is_in_a_library_once` |  |
| PIPE-4 | Must | `packages/server/tests/test_tracklists_api.py::test_switching_makes_the_operator_s_choice_active_and_republishes`<br>`packages/server/tests/test_performance_edits_api.py::test_a_new_title_rewrites_the_audio_and_leaves_the_cover`<br>`packages/server/tests/test_performance_edits_api.py::test_a_new_artwork_rewrites_only_the_cover` |  |
| PIPE-5 | Must | `packages/server/tests/test_pipeline_faults.py::test_a_server_killed_at_any_point_restarts_to_the_same_published_result`<br>`packages/server/tests/test_pipeline_faults.py::test_a_server_killed_around_a_republish_s_move_restarts_to_the_same_published_result`<br>`packages/server/tests/test_pipeline_faults.py::test_a_server_killed_in_the_notify_step_notifies_on_restart_and_leaves_the_publication` |  |

## 9.1 First run, sign-in and sessions

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| SETUP-1 | Must | `packages/server/tests/test_setup.py::test_before_setup_the_api_answers_503_and_pages_redirect`<br>`packages/server/tests/test_setup.py::test_what_passes_before_setup`<br>`e2e/tests/s1-setup-and-sign-in.spec.ts::a fresh instance is set up and opens on the empty Archive, signed in` |  |
| SETUP-2 | Must | `packages/server/tests/test_setup.py::test_serve_prints_a_token_that_sets_up`<br>`packages/server/tests/test_setup.py::test_a_token_is_long_random_and_only_itself`<br>`packages/server/tests/test_secrets_in_output.py::test_no_secret_reaches_any_output` |  |
| SETUP-3 | Must | `packages/server/tests/test_setup.py::test_a_non_loopback_host_gets_the_two_ways_forward`<br>`packages/server/tests/test_setup.py::test_the_wizard_answers_loopback_and_the_base_url_only`<br>`web/src/App.test.tsx::a host the setup page is not served to gets the server's explanation (SETUP-3)` |  |
| SETUP-4 | Must | `packages/server/tests/test_setup.py::test_a_missing_a_wrong_and_a_reused_token_get_the_same_answer`<br>`packages/server/tests/test_setup.py::test_five_wrong_tokens_end_it_and_the_log_says_what_next`<br>`web/src/App.test.tsx::before setup, every page opens setup, which signs in and returns to the screen asked for` |  |
| SETUP-5 | Must | `packages/server/tests/test_setup.py::test_setup_creates_the_administrator_signs_them_in_and_closes`<br>`packages/server/tests/test_setup.py::test_an_administrator_made_elsewhere_closes_setup`<br>`e2e/tests/s1-setup-and-sign-in.spec.ts::the first library can be skipped, and is offered again at its address` |  |
| AUTH-1 | Must | `packages/server/tests/test_api_auth.py::test_a_refused_sign_in_never_says_which_was_wrong`<br>`packages/server/tests/test_auth_passwords.py::test_the_hash_is_argon2id_and_does_not_contain_the_password`<br>`packages/server/tests/test_auth_passwords.py::test_no_user_costs_a_real_check` |  |
| AUTH-2 | Must | `packages/server/tests/test_auth_passwords.py::test_any_password_of_an_allowed_length_is_accepted`<br>`packages/server/tests/test_setup.py::test_a_rejected_password_keeps_the_token`<br>`web/src/App.test.tsx::before setup, every page opens setup, which signs in and returns to the screen asked for`<br>work package 7.6 | Partly: only the setup form is checked for showing the rule; there is no change-password form yet (work package 7.6). |
| AUTH-3 | Must | `packages/server/tests/test_auth_throttle.py::test_the_wait_doubles_with_each_failure_up_to_a_minute`<br>`packages/server/tests/test_api_auth.py::test_repeated_failures_are_slowed`<br>`packages/server/tests/test_auth_throttle.py::test_the_refusal_says_to_try_later_and_not_why` |  |
| AUTH-4 | Must | `packages/server/tests/test_auth_sessions.py::test_the_app_sets_the_cookie_and_reads_it_back`<br>`packages/server/tests/test_auth_sessions.py::test_a_session_ends_seven_days_after_its_last_use`<br>`packages/server/tests/test_auth_sessions.py::test_a_session_ends_thirty_days_after_it_began_however_much_it_is_used` |  |
| AUTH-5 | Must | `packages/server/tests/test_api_auth.py::test_changing_the_password_ends_the_other_sessions`<br>`packages/server/tests/test_api_auth.py::test_changing_the_password_needs_the_current_one`<br>`packages/server/tests/test_api_auth.py::test_ending_other_sessions_keeps_this_one`<br>work package 7.6 | Partly: only the API is checked (sign-out also in web/src/App.test.tsx); the Settings screens for password and sessions come with work package 7.6. |
| AUTH-6 | Must | `packages/server/tests/test_authz_coverage.py::test_every_route_is_checked_or_public`<br>`packages/server/tests/test_authz_coverage.py::test_a_route_added_without_a_check_fails`<br>`packages/server/tests/test_authz_coverage.py::test_every_checked_route_refuses_a_request_without_an_actor` |  |
| AUTH-7 | Must | `packages/server/tests/test_api_auth.py::test_a_key_is_shown_once_and_stored_as_a_hash`<br>`packages/server/tests/test_api_auth.py::test_a_key_acts_as_its_user_and_records_its_use`<br>`packages/server/tests/test_api_auth.py::test_a_key_never_works_on_the_session_routes`<br>work package 7.6 | Partly: only the API is checked (revoking is test_a_revoked_key_stops_working); the Settings screen for keys comes with work package 7.6. |
| AUTH-8 | Must | `packages/server/tests/test_cli.py::test_the_admin_commands_are_audited_and_hold_no_password`<br>`packages/server/tests/test_plugins_api.py::test_an_instance_is_created_with_its_secret_kept_apart`<br>`packages/server/tests/test_libraries_api.py::test_a_library_is_renamed_and_its_settings_changed`<br>`packages/server/tests/test_plugins_api.py::test_secrets_are_replaced_kept_and_cleared` | Each action is checked in its own test (sign-in, sign-out, password and keys in test_api_auth.py; a change to an instance here). Instance settings are read-only in v0.1 (CFG-2), so there is no change of them to audit. |
| AUTH-9 | Should | `packages/server/tests/test_api_auth.py::test_the_audit_log_is_newest_first_and_pages`<br>work package 7.6 | Partly: only the API's order and paging are checked; the Settings view comes with work package 7.6. |

## 9.2 Libraries

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| LIB-1 | Must | `packages/server/tests/test_libraries_api.py::test_a_library_is_created_with_its_marker_and_defaults`<br>`packages/server/tests/test_libraries_api.py::test_a_library_has_its_own_settings`<br>`e2e/tests/s2-url-to-published-file.spec.ts::a pasted URL becomes a published .m4a with tags and artwork, and the player is notified, after one confirmation` |  |
| LIB-2 | Must | `packages/server/tests/test_tagging.py::test_the_genre_is_the_library_s`<br>`packages/server/tests/test_libraries_api.py::test_a_library_is_created_with_its_marker_and_defaults`<br>`packages/server/tests/test_chapters_cue_quoting.py::test_every_field_is_quoted`<br>work package 8.1 | Partly: no test follows a non-default library genre into the published CUE file; the CUE renderer is only checked on a genre it is given. |
| LIB-3 | Must | `packages/server/tests/test_libraries_api.py::test_a_library_is_created_with_its_marker_and_defaults`<br>`packages/server/tests/test_storage_local.py::test_create_marker_never_creates_the_root`<br>`web/src/App.test.tsx::the first library is created in the folder offered, through the plugin and library routes`<br>work package 8.1 | Partly: no test refuses a directory that exists but cannot be written to. |
| LIB-4 | Should | `packages/server/tests/test_libraries_api.py::test_one_library_per_storage_instance_and_per_name`<br>`web/src/lib/LibraryPicker.test.tsx::a required choice with one library chooses it without asking, and names it`<br>`web/src/routes/ingest/IngestScreen.test.tsx::with two libraries, one must be chosen, and the preview is for it (LIB-4)` |  |
| LIB-5 | Could | `packages/server/tests/test_libraries_api.py::test_a_library_is_renamed_and_its_settings_changed`<br>`packages/server/tests/test_libraries_api.py::test_a_refused_change_saves_nothing`<br>`web/src/routes/settings/libraries/LibrariesSection.test.tsx::a library is renamed, and its genre and players change (LIB-5)`<br>work package 8.4 | Partly: the documentation on moving the directory and updating the mount is not written yet (work package 8.4). |

## 9.3 Ingest

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| ING-1 | Must | `web/src/routes/ingest/IngestScreen.test.tsx::the screen opens on an address field, with the only library chosen and named, and queues nothing`<br>`web/src/routes/ingest/IngestScreen.test.tsx::the preview is a job with its progress and a link to it, and shows the item once fetched (ING-3)`<br>`web/src/routes/ingest/TracklistForm.test.tsx::the hand-off is read from the address, cleared from it, and previewed; nothing is sent until the operator confirms`<br>work package 8.1 | Partly: no test checks that the tracklist area is separate, or that a file can be dropped there. |
| ING-2 | Must | `packages/server/tests/test_ingest_api.py::test_a_url_is_recognised_offline`<br>`packages/server/tests/test_ingest_api.py::test_an_unsupported_url_names_the_sources_and_what_they_accept`<br>`web/src/routes/ingest/IngestScreen.test.tsx::a recognised address says which source claims it, what it is and its canonical form (ING-2)` |  |
| ING-3 | Must | `web/src/routes/ingest/IngestScreen.test.tsx::the preview is a job with its progress and a link to it, and shows the item once fetched (ING-3)`<br>`packages/server/tests/test_ingest_api.py::test_a_preview_can_be_cancelled`<br>`packages/server/tests/test_ingest_api.py::test_a_failed_preview_is_explained_like_any_job` |  |
| ING-4 | Must | `packages/server/tests/test_ingest_api.py::test_a_playlist_says_how_many_items_it_would_queue`<br>`web/src/routes/ingest/IngestScreen.test.tsx::a playlist says how many items adding it would queue (ING-4)`<br>`packages/server/tests/test_subscriptions_api.py::test_the_backfill_choices_show_their_counts_before_confirmation` |  |
| ING-5 | Must | `packages/server/tests/test_ingest_api.py::test_a_live_or_upcoming_item_is_refused`<br>`packages/server/tests/test_ingest_api.py::test_the_ingest_job_stops_an_item_that_turned_out_live`<br>`web/src/routes/ingest/IngestScreen.test.tsx::a live item is refused with that reason, and cannot be added (ING-5)` |  |
| ING-6 | Must | `web/src/routes/ingest/TracklistForm.test.tsx::the hand-off is read from the address, cleared from it, and previewed; nothing is sent until the operator confirms`<br>`web/src/routes/ingest/TracklistForm.test.tsx::a hand-off over the parser's limits is refused before anything is shown or sent (ING-6, ING-10)`<br>`web/src/lib/handoff.test.ts::inflation stops at the limit, however far the payload would expand`<br>`web/src/cut-opener.test.ts` | The opener is cut before the app runs (cut-opener.test.ts), so the sending page cannot redirect the tab; release check 2 covers real browsers. |
| ING-7 | Must | `web/src/routes/ingest/TracklistForm.test.tsx::#paste=%s is explained, the downloaded file first and the paste box second (ING-7)`<br>`e2e/tests/m5-ingest-handoff-fallbacks.spec.ts::each #paste= reason is explained, the downloaded file first, and the file gives the preview`<br>release check 2 |  |
| ING-8 | Must | `packages/server/tests/test_ingest_tracklists_api.py::test_a_preview_shows_every_row_and_what_the_plan_does_with_it`<br>`web/src/routes/ingest/TracklistForm.test.tsx::the hand-off is read from the address, cleared from it, and previewed; nothing is sent until the operator confirms`<br>`e2e/tests/s3-tracklist-to-chapters.spec.ts::S3: a bookmarklet export for a published recording gives it chapters and a CUE sidecar after one confirmation, and its cover is not rewritten` |  |
| ING-9 | Must | `packages/server/tests/test_ingest_tracklists_api.py::test_a_draft_that_names_no_recording_is_accepted_and_imports_with_none`<br>`web/src/routes/ingest/TracklistForm.test.tsx::a CUE sheet that names no recording asks for the performance, and a picked one is sent with it (ING-9, ING-14)`<br>`web/src/routes/ingest/TracklistForm.test.tsx::pasted text with an address for its recording adds the recording (ING-9)` |  |
| ING-10 | Must | `packages/server/tests/test_ingest_tracklists_api.py::test_a_refused_draft_says_which_limit_or_rule_it_broke`<br>`web/src/routes/ingest/TracklistForm.test.tsx::a hand-off over the parser's limits is refused before anything is shown or sent (ING-6, ING-10)`<br>`web/src/routes/ingest/TracklistForm.test.tsx::a hand-off cut short on its way is damaged (ING-10)` |  |
| ING-11 | Must | `packages/server/tests/test_ingest_tracklists_api.py::test_a_refused_draft_says_which_limit_or_rule_it_broke`<br>`packages/server/tests/test_ingest_tracklists_api.py::test_a_preview_writes_no_row_and_queues_nothing`<br>`web/src/routes/ingest/TracklistForm.test.tsx::Discard empties the draft and sends nothing` |  |
| ING-12 | Must | `web/src/routes/ingest/IngestScreen.test.tsx::confirming shows the performance and its jobs, with links (ING-12)`<br>`packages/server/tests/test_ingest_api.py::test_confirming_adds_the_item_once`<br>`packages/server/tests/test_ingest_tracklists_api.py::test_a_submission_sent_twice_queues_one_import` |  |
| ING-13 | Must | `web/src/routes/ingest/IngestScreen.test.tsx::a session that ended keeps the draft, and signing in again brings it back (ING-13)`<br>`web/src/routes/ingest/IngestScreen.test.tsx::a server that does not answer keeps the draft on screen (ING-13)`<br>`web/src/routes/ingest/TracklistForm.test.tsx::a session that ended keeps the draft, and signing in again brings it back (ING-13)` |  |
| ING-14 | Should | `packages/server/tests/test_ingest_tracklists_api.py::test_a_cue_sheet_has_the_same_preview`<br>`web/src/routes/ingest/TracklistForm.test.tsx::a CUE sheet that names no recording asks for the performance, and a picked one is sent with it (ING-9, ING-14)`<br>`packages/server/tests/test_setlist_manual.py::test_a_hand_written_sheet_reads_as_a_tracklist` |  |
| ING-15 | Should | `web/src/routes/ingest/ImportForm.test.tsx::a scan is the dry run: what would be imported, and why the rest is skipped (IMP-2)`<br>`web/src/routes/ingest/ImportForm.test.tsx::importing queues the files' jobs, and again queues nothing (IMP-3, IMP-5)`<br>`packages/server/tests/test_import_dir.py::test_the_scan_route_is_the_dry_run` |  |

## 9.4 Subscriptions and schedules

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| SUB-1 | Must | `packages/server/tests/test_subscriptions_api.py::test_a_preset_shows_its_next_three_run_times`<br>`packages/server/tests/test_subscriptions_api.py::test_an_unreadable_schedule_is_refused_with_its_field`<br>`web/src/routes/ingest/SubscribeForm.test.tsx::a cron expression shows its next three runs, and one that cannot be read is refused on its field (SUB-1)` |  |
| SUB-2 | Must | `packages/server/tests/test_subscriptions_api.py::test_the_backfill_choices_show_their_counts_before_confirmation`<br>`packages/server/tests/test_subscriptions.py::test_the_first_run_applies_the_backfill_choice`<br>`web/src/routes/ingest/SubscribeForm.test.tsx::each backfill choice shows what subscribing adds now, before it is confirmed (SUB-2)` |  |
| SUB-3 | Must | `packages/server/tests/test_subscriptions.py::test_runs_queue_only_what_is_new_across_several_runs`<br>`packages/server/tests/test_subscriptions.py::test_an_item_already_in_the_library_is_skipped`<br>`packages/server/tests/test_subscriptions.py::test_an_upcoming_item_is_queued_once_it_has_ended` |  |
| SUB-4 | Must | `packages/server/tests/test_subscriptions_api.py::test_a_subscription_can_be_paused_and_resumed`<br>`packages/server/tests/test_subscriptions_api.py::test_a_subscription_can_be_run_now`<br>`packages/server/tests/test_subscriptions_api.py::test_deleting_a_subscription_keeps_its_performances` |  |
| SUB-5 | Must | `packages/server/tests/test_subscriptions_api.py::test_subscribing_creates_it_and_runs_it_once_at_once`<br>`packages/server/tests/test_subscriptions_api.py::test_a_subscription_whose_last_three_runs_failed_needs_attention`<br>`web/src/routes/settings/subscriptions/SubscriptionsSection.test.tsx::Settings lists each subscription with its schedule, its last and next checks, and what needs attention (SUB-5)` |  |
| SUB-6 | Must | `packages/server/tests/test_subscriptions.py::test_a_server_outage_gives_one_catch_up_run_per_subscription`<br>`packages/server/tests/test_scheduler.py::test_an_outage_gives_one_catch_up_run_not_one_per_missed_time`<br>`packages/server/tests/test_scheduler.py::test_start_runs_a_tick_at_once_and_stop_ends_the_loop` |  |
| SUB-7 | Should | `packages/server/tests/test_subscriptions.py::test_a_run_applies_the_title_filter`<br>`packages/server/tests/test_subscriptions_api.py::test_subscribing_with_a_title_filter_keeps_it`<br>`web/src/routes/ingest/SubscribeForm.test.tsx::a title filter is counted and sent (SUB-7)` |  |

## 9.5 Sources and downloads

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| SRC-1 | Must | `packages/server/tests/test_youtube_runner.py::test_yt_dlp_runs_in_its_own_group_with_a_minimal_environment`<br>`packages/server/tests/test_youtube_runner.py::test_cancelling_mid_download_stops_the_group_and_cleans_up`<br>`packages/server/tests/test_youtube_runner.py::test_a_finished_run_waits_for_the_rest_of_its_group` |  |
| SRC-2 | Must | `packages/server/tests/test_youtube_runner.py::test_yt_dlp_runs_in_its_own_group_with_a_minimal_environment`<br>`packages/server/tests/test_youtube_runner.py::test_download_refuses_refs_it_did_not_make` |  |
| SRC-3 | Must | `packages/server/tests/test_youtube_settings.py::test_a_job_with_unreadable_cookies_fails_and_never_runs_without_them`<br>`packages/server/tests/test_youtube_settings.py::test_the_server_enforces_the_notice_on_every_way_of_saving`<br>`packages/server/tests/test_youtube_argv.py::test_cookie_free_by_default` |  |
| SRC-4 | Must | `packages/server/tests/test_youtube_settings.py::test_no_credential_reaches_an_argument_or_the_job_log`<br>`packages/server/tests/test_secrets_in_output.py::test_no_secret_reaches_any_output`<br>`packages/server/tests/test_youtube_infojson.py::test_ytdlp_writes_cookie_values_and_scrub_removes_them`<br>work package 8.5 | Partly: logs, job logs, the database and the info.json are searched, but no test searches a published file for a cookie or a token; 8.5 adds one (product owner, 2026-12-21). |
| SRC-5 | Should | `packages/server/tests/test_youtube_settings.py::test_a_proxy_address_is_accepted`<br>`packages/server/tests/test_youtube_settings.py::test_a_wrong_proxy_address_is_refused_beside_its_field` |  |
| SRC-6 | Must | `packages/server/tests/test_youtube_runner.py::test_the_format_chain_prefers_stereo_aac` |  |
| SRC-7 | Must | `packages/server/tests/test_pipeline.py::test_requests_to_one_instance_are_paced_and_others_are_not`<br>`packages/server/tests/test_pipeline.py::test_downloads_from_one_instance_wait_for_a_free_slot`<br>`packages/server/tests/test_youtube_runner.py::test_the_limiter_spaces_runs_and_counts_downloads` |  |
| SRC-8 | Should | work package 7.4 |  |
| SRC-9 | Must | `packages/server/tests/test_default_instances.py`<br>`e2e/tests/s2-url-to-published-file.spec.ts::a fresh install has the YouTube source, which recognises a YouTube address with no request` |  |

## 9.6 Tracklists and chapters

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| SET-1 | Must | `packages/server/tests/test_tracklists_api.py::test_the_list_shows_each_tracklist_the_active_one_first`<br>`packages/server/tests/test_schema.py::test_one_active_tracklist_per_performance`<br>`packages/server/tests/test_performances_api.py::test_a_performance_page_shows_what_arc_3_names`<br>work package 8.1 | Partly: the API gives each tracklist's provider, import time, row count and timing; no component test asserts that the Archive shows the row count and whether it is timed. |
| SET-2 | Must | `packages/server/tests/test_tracklists.py::test_set_2_s_order_picks_the_active_tracklist`<br>`packages/server/tests/test_tracklists.py::test_an_operator_s_choice_survives_a_later_import_and_a_retry`<br>`packages/server/tests/test_tracklists_api.py::test_switching_makes_the_operator_s_choice_active_and_republishes` |  |
| SET-3 | Must | `packages/server/tests/test_setlist_youtube.py::TestYouTubeChaptersContract`<br>`packages/server/tests/test_pipeline.py::test_a_recording_s_chapters_and_description_become_tracklists` |  |
| SET-4 | Must | `web/src/routes/archive/editor/ChapterEditor.test.tsx::the editor shows the active tracklist as rows of timecode, artist and title, with the plan beside them`<br>`web/src/routes/archive/editor/ChapterEditor.test.tsx::rows are added, deleted and moved, and the edit is saved in their new order`<br>`web/src/lib/timecode.test.ts::reads H:MM:SS, MM:SS and seconds (SET-4)` |  |
| SET-5 | Must | `web/src/routes/archive/editor/ChapterEditor.test.tsx::a timecode that cannot be read is marked on its row as the operator types`<br>`web/src/routes/archive/editor/ChapterEditor.test.tsx::saving is refused while any row is invalid, and nothing is sent`<br>`web/src/routes/archive/editor/ChapterEditor.test.tsx::a failed save keeps every edit, and marks what the server refused on its row` |  |
| SET-6 | Must | `web/src/routes/archive/editor/ChapterEditor.test.tsx::the plan beside the rows is the server's, for the rows as they are now`<br>`packages/server/tests/test_tracklists_api.py::test_the_preview_marks_each_problem_on_its_row_and_stores_nothing` |  |
| SET-7 | Must | `packages/server/tests/test_tracklists_api.py::test_a_saved_edit_is_a_new_active_tracklist_that_keeps_the_original_and_republishes`<br>`web/src/routes/archive/editor/ChapterEditor.test.tsx::a saved edit becomes the tracklist the editor starts from, and names its republish`<br>`e2e/tests/m5-chapter-editor.spec.ts::the operator edits the active tracklist from the performance's page, and the edit is published` |  |
| SET-8 | Must | `packages/server/tests/test_tracklists_api.py::test_an_untimed_edit_publishes_its_rows_as_skipped_and_no_chapters`<br>`packages/server/tests/test_validation.py::test_confidence_threshold_skips_estimated_timings`<br>`packages/server/tests/test_render.py::test_a_plan_with_no_tracks_is_one_track_with_every_row_skipped` |  |

## 9.7 Renditions and publication

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| PUB-1 | Must | `packages/server/tests/test_pipeline.py::test_an_item_becomes_a_published_m4a_with_tags_and_a_cover`<br>`packages/server/tests/test_pipeline.py::test_an_active_tracklist_gives_chapters_and_a_cue_sheet`<br>`packages/server/tests/test_pipeline.py::test_a_working_copy_s_own_chapters_and_tags_are_never_published` |  |
| PUB-2 | Must | `packages/server/tests/test_pipeline.py::test_a_republish_with_nothing_changed_rewrites_nothing`<br>`packages/server/tests/test_pipeline_faults.py::test_a_server_killed_at_any_point_restarts_to_the_same_published_result`<br>`packages/server/tests/test_atomic.py::test_atomic_write_cleans_up_on_failure` |  |
| PUB-3 | Must | `packages/server/tests/test_pipeline.py::test_an_item_becomes_a_published_m4a_with_tags_and_a_cover`<br>`packages/server/tests/test_performance_edits_api.py::test_an_upload_replaces_the_artwork_and_republishes`<br>`packages/server/tests/test_performance_edits_api.py::test_an_image_over_the_global_limit_is_accepted_by_the_upload_alone` |  |
| PUB-4 | Must | `packages/server/tests/test_tagging.py::test_publication_tags_name_the_source_neutrally`<br>`packages/server/tests/test_pipeline.py::test_an_active_tracklist_gives_chapters_and_a_cue_sheet` |  |
| PUB-5 | Must | `packages/server/tests/test_performance_edits_api.py::test_an_edit_that_moves_the_files_moves_the_cover_and_rewrites_the_audio`<br>`packages/server/tests/test_tagging.py::test_an_edited_value_replaces_the_source_s`<br>`packages/server/tests/test_performer_credit.py::test_clearing_the_performer_falls_back_to_the_tracklist_s_then_the_source_s` |  |
| PUB-6 | Must | `packages/server/tests/test_layout.py::test_random_hostile_values_always_give_a_valid_path`<br>`packages/server/tests/test_layout.py::test_the_default_layout_is_one_folder_per_set`<br>`web/src/routes/settings/libraries/LibrariesSection.test.tsx::a layout is previewed as it is typed, and one the server refuses says why beside the field (PUB-6)` |  |
| PUB-7 | Must | `packages/server/tests/test_pipeline.py::test_a_path_another_performance_publishes_to_is_refused_before_any_write`<br>`packages/server/tests/test_layout.py::test_a_path_another_performance_uses_is_refused_naming_both`<br>`packages/server/tests/test_performance_edits_api.py::test_an_edit_onto_another_performance_s_path_is_refused_naming_both` |  |
| PUB-8 | Must | `packages/server/tests/test_library_storage.py::test_the_marker_is_checked_again_at_every_write`<br>`packages/server/tests/test_storage_local.py::test_the_wrong_share_is_refused`<br>`packages/sdk/src/boardtape_sdk/testing/contracts/storage.py::StorageDriverContract::test_check_marker_refuses_a_root_without_a_marker` |  |
| PUB-9 | Must | `packages/server/tests/test_layout.py::test_paths_that_differ_only_by_case_collide`<br>`packages/server/tests/test_storage_local.py::test_a_key_that_differs_only_in_case_is_a_conflict`<br>`packages/server/tests/test_layout.py::test_keys_are_compared_case_folded_and_nfc` |  |
| PUB-10 | Must | `packages/server/tests/test_staging_sweep.py::test_only_a_dead_jobs_staging_files_go`<br>`packages/server/tests/test_staging_sweep.py::test_a_running_jobs_files_are_named_for_its_lease_and_kept`<br>`packages/server/tests/test_staging_sweep.py::test_the_server_sweeps_at_startup_and_stops_the_sweep_on_shutdown` |  |
| PUB-11 | Must | `packages/server/tests/test_pipeline.py::test_a_download_retry_never_builds_on_what_an_attempt_left`<br>`packages/server/tests/test_youtube_runner.py::test_a_download_starts_from_an_empty_directory`<br>`packages/server/tests/test_youtube_runner.py::test_a_cancelled_job_left_by_a_crash_is_retried_from_scratch` |  |
| PUB-12 | Should | `packages/server/tests/test_relayout.py::test_changing_the_layout_alone_moves_nothing`<br>`packages/server/tests/test_relayout.py::test_the_move_tells_players_the_old_and_the_new_paths`<br>`web/src/routes/settings/libraries/LibrariesSection.test.tsx::files move to a new layout only when that is pressed, once it is saved (PUB-12)` |  |

## 9.8 Reconciliation and deletion

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| REC-1 | Must | `packages/server/tests/test_reconcile.py::test_a_check_reports_each_file_and_writes_nothing_to_the_library` |  |
| REC-2 | Must | `packages/server/tests/test_reconcile.py::test_a_check_reports_each_file_and_writes_nothing_to_the_library`<br>`packages/server/tests/test_reconcile.py::test_a_performance_check_checks_only_that_performance`<br>`web/src/routes/settings/libraries/LibrariesSection.test.tsx::files are checked on request, and a refusal is said in place (REC-2)` |  |
| REC-3 | Must | `packages/server/tests/test_reconcile.py::test_a_republish_restores_missing_files_and_tells_the_players`<br>`packages/server/tests/test_reconcile.py::test_a_changed_file_is_replaced_only_once_the_operator_confirms_it`<br>`web/src/routes/archive/PerformanceRepairs.test.tsx::a changed file is replaced only once it is chosen and the replacement confirmed (REC-3)` |  |
| REC-4 | Must | `packages/server/tests/test_reconcile.py::test_a_file_boardtape_did_not_publish_is_never_replaced`<br>`packages/server/tests/test_reconcile.py::test_a_check_reports_each_file_and_writes_nothing_to_the_library`<br>`packages/server/tests/test_trash.py::test_a_file_changed_outside_boardtape_is_left_where_it_is` |  |
| REC-5 | Must | `packages/server/tests/test_reconcile.py::test_a_repair_with_nothing_left_to_do_changes_nothing_and_notifies_no_player` |  |
| REC-6 | Must | `packages/server/tests/test_pipeline.py::test_an_item_becomes_a_published_m4a_with_tags_and_a_cover`<br>`packages/server/tests/test_reconcile.py::test_a_republish_without_its_working_copy_says_so_and_offers_a_download`<br>`packages/server/tests/test_trash.py::test_the_purge_removes_the_files_folders_and_record_after_30_days` |  |
| REC-7 | Must | `packages/server/tests/test_trash.py::test_delete_moves_the_files_to_the_trash_and_tells_the_players`<br>`web/src/routes/archive/PerformanceTrash.test.tsx::Delete asks first, and says what happens to the files (REC-7)`<br>`e2e/tests/m6-trash.spec.ts::the operator deletes a performance to the trash, then restores it` |  |
| REC-8 | Should | `packages/server/tests/test_trash.py::test_restore_puts_the_files_back_and_tells_the_players`<br>`packages/server/tests/test_trash.py::test_the_purge_removes_the_files_folders_and_record_after_30_days`<br>`web/src/routes/archive/PerformanceTrash.test.tsx::a deleted performance says when it goes for good, and is restored (REC-8)` |  |
| REC-9 | Should | `packages/server/tests/test_reconcile.py::test_the_scheduled_check_is_off_until_it_is_turned_on`<br>`web/src/routes/settings/libraries/LibrariesSection.test.tsx::the scheduled check is off until it is turned on, by a preset or a cron expression (REC-2)` | The component test's title names REC-2; what it checks is REC-9. |

## 9.9 Players

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| PLY-1 | Must | `packages/server/tests/test_notify.py::test_a_burst_of_publications_causes_one_notification_per_player`<br>`packages/server/tests/test_notify.py::test_publishes_during_the_debounce_share_its_job_and_one_behind_a_running_job_follows_it`<br>`e2e/tests/s2-url-to-published-file.spec.ts::a pasted URL becomes a published .m4a with tags and artwork, and the player is notified, after one confirmation` |  |
| PLY-2 | Must | `packages/server/tests/test_notify.py::test_a_failing_player_leaves_its_publications_published`<br>`packages/server/tests/test_notify.py::test_a_player_that_may_be_retried_is_told_again_and_only_it`<br>`packages/server/tests/test_notify.py::test_the_worker_waits_as_long_as_the_player_asked` |  |
| PLY-3 | Must | `packages/server/tests/test_player_webhook.py::test_a_signed_delivery_passes_the_receivers_checks`<br>`packages/server/tests/test_player_webhook.py::test_a_replayed_delivery_is_rejected`<br>`packages/server/tests/test_player_webhook.py::test_the_readmes_receiver_accepts_a_delivery_and_refuses_a_replay` |  |
| PLY-4 | Should | `packages/server/tests/test_player_webhook.py::test_a_templated_request_fills_in_its_variables`<br>release check 3<br>work package 8.1 | Partly: no test runs the documented Jellyfin, Plex and Navidrome examples; release check 3 tries one against a real media server. |
| PLY-5 | Must | `packages/server/tests/test_player_music_assistant.py::test_the_rescan_is_scoped_to_the_chosen_source_and_every_media_type`<br>`packages/server/tests/test_player_music_assistant.py::test_a_delivery_over_a_real_websocket`<br>release check 3 |  |
| PLY-6 | Must | `web/src/routes/settings/players/PlayersSection.test.tsx::inside Home Assistant, the Music Assistant found is offered, then its token, then its library sources (PLY-6)`<br>`packages/server/tests/test_plugins_api.py::test_the_library_sources_are_listed_then_one_is_chosen`<br>`packages/server/tests/test_music_assistant_discovery.py::test_inside_home_assistant_the_route_offers_the_music_assistant_found` |  |
| PLY-7 | Must | `packages/server/tests/test_plugins_api.py::test_a_test_notification_reaches_the_receiver`<br>`web/src/routes/settings/players/PlayersSection.test.tsx::a test notification shows its result in place, and one that fails says why and what to do (PLY-7)`<br>`e2e/tests/m7-players.spec.ts::a player is added to a library, tested, and says why a test did not arrive` |  |
| PLY-8 | Must | work package 8.4<br>work package 8.2 | 8.4's review of the documentation is the check, recorded at 8.2 with the manual checks (product owner, 2026-12-21). The README says this already. |

## 9.10 Activity

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| ACT-1 | Must | `web/src/routes/activity/ActivityScreen.test.tsx::the list comes from the snapshot fetched after the stream is ready, newest first`<br>`packages/server/tests/test_jobs_api.py::test_the_list_is_newest_first_and_pages`<br>`web/src/routes/activity/jobs.test.ts::progress, stage and status in words`<br>work package 8.1 | Partly: no test asserts that the target links to its performance or subscription, or that the queued, started and last-updated times are shown. |
| ACT-2 | Must | `web/src/routes/activity/ActivityScreen.test.tsx::the status and library filters ask the server, and live events respect them`<br>`web/src/routes/activity/ActivityScreen.test.tsx::an empty list says so and links to Ingest`<br>`web/src/routes/activity/ActivityScreen.test.tsx::older jobs load page by page` |  |
| ACT-3 | Must | `web/src/routes/activity/ActivityScreen.test.tsx::a job's view has its own address, shows its failure, log and warnings, and stays live`<br>`packages/server/tests/test_jobs_api.py::test_the_detail_of_a_failed_job`<br>`packages/server/tests/test_secrets_in_output.py::test_no_secret_reaches_any_output` |  |
| ACT-4 | Must | `packages/server/tests/test_events.py::test_a_job_change_reaches_an_open_stream`<br>`packages/server/tests/test_events.py::test_a_stream_needs_a_signed_in_actor`<br>`packages/server/tests/test_events.py::test_streams_hold_no_connection` |  |
| ACT-5 | Must | `web/src/routes/activity/ActivityScreen.test.tsx::when the stream drops the rows stay as last known and the screen says they may be out of date`<br>`web/src/routes/activity/ActivityScreen.test.tsx::on reconnecting it fetches a fresh snapshot: missed changes appear and no row is doubled`<br>`web/src/routes/activity/stream.test.ts::the backoff doubles with each failure in a row, up to 30 seconds, and starts again after a ready` |  |
| ACT-6 | Must | `web/src/routes/activity/ActivityScreen.test.tsx::cancel asks first, then shows cancelling until the job has stopped`<br>`packages/server/tests/test_jobs_api.py::test_the_detail_says_why_an_action_is_not_available`<br>`packages/server/tests/test_jobs_api.py::test_cancel_of_a_running_pipeline_step_waits_for_its_worker` |  |
| ACT-7 | Must | `packages/server/tests/test_job_retention.py::test_finished_jobs_go_with_their_logs_after_90_days`<br>`packages/server/tests/test_job_retention.py::test_a_performance_keeps_its_latest_job_of_each_kind`<br>`e2e/tests/m3-activity-fake-job.spec.ts::jobs survive a restart, and the screen reconnects on its own` |  |
| ACT-8 | Should | `web/src/routes/activity/jobs.test.ts::a queued job says what it waits for (ACT-8)`<br>`packages/server/tests/test_job_worker.py::test_a_rate_limit_waits_at_least_as_long_as_asked`<br>work package 8.1 | Partly: what a job waits for and when it next runs are worked out, but no component test shows the time, or that the wait is a rate limit. |

## 9.11 Archive

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| ARC-1 | Must | `packages/server/tests/test_performances_api.py::test_the_list_shows_what_arc_1_names_newest_added_first`<br>`packages/server/tests/test_performances_api.py::test_a_list_of_5000_performances_pages_completely_and_stays_cheap`<br>`web/src/routes/archive/ArchiveScreen.test.tsx::the list shows each performance's title, performer, date, duration, state and library, newest first` |  |
| ARC-2 | Must | `web/src/routes/archive/ArchiveScreen.test.tsx::an empty archive offers Ingest (ARC-2)`<br>`web/src/routes/archive/ArchiveScreen.test.tsx::an empty archive explains import-dir (ARC-2)` |  |
| ARC-3 | Must | `packages/server/tests/test_performances_api.py::test_a_performance_page_shows_what_arc_3_names`<br>`web/src/routes/archive/ArchiveScreen.test.tsx::a performance's page shows its metadata, source, tracklists, chapter plan, publication and jobs (ARC-3)` |  |
| ARC-4 | Must | `web/src/routes/archive/PerformanceRepairs.test.tsx::the files are checked, and the performance published again, from its Publication section (ARC-4)`<br>`web/src/routes/archive/editor/ChapterEditor.test.tsx::the performance's page switches the active tracklist, and says what it queued`<br>`web/src/routes/ingest/TracklistForm.test.tsx::Attach a tracklist opens the screen with the performance chosen, at the screen's own address (ARC-4)` | These cover check, republish, switch and attach; editing, opening the editor and deleting are checked by the tests of PUB-5, SET-4 and REC-7. |
| ARC-5 | Must | `web/src/routes/archive/ArchiveScreen.test.tsx::the five problems of ARC-5 are each named, with what they concern and their own next step`<br>`packages/server/tests/test_reconcile.py::test_a_check_reports_each_file_and_writes_nothing_to_the_library`<br>`packages/server/tests/test_reconcile.py::test_an_unreachable_storage_stops_the_check_before_it_records_anything` |  |
| ARC-6 | Must | `web/src/routes/archive/ArchiveScreen.test.tsx::a long title is shown in full, to wrap rather than be cut (ARC-6)`<br>`web/src/routes/archive/ArchiveScreen.test.tsx::the list shows each performance's title, performer, date, duration, state and library, newest first`<br>work package 8.1 | Partly: no test covers a long path, and wrapping is not checked in a real browser's layout. |

## 9.12 Settings, plugins and diagnostics

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| CFG-1 | Must | `web/src/routes/settings/SettingsScreen.test.tsx::the sections are CFG-1's, each with an address of its own (UI-5)`<br>`e2e/tests/m7-settings-sections.spec.ts::a section of Settings is reached from the navigation, and a reload returns to it`<br>work package 7.6 | Partly: the Security section is not built yet (7.6), so only seven of the eight sections are reachable. |
| CFG-2 | Must | `packages/server/tests/test_settings_api.py::test_each_setting_says_where_its_value_came_from`<br>`packages/server/tests/test_settings_api.py::test_only_an_administrator_reads_them_and_nobody_changes_them`<br>`web/src/routes/settings/diagnostics/BootSettings.test.tsx::settings the UI has never heard of are listed, with their values and where they came from` |  |
| CFG-3 | Must | `packages/server/tests/test_plugins_api.py::test_a_refused_update_changes_nothing`<br>`web/src/routes/settings/forms/InstanceForm.test.tsx::a plugin the UI has never seen is configured, every setting of it`<br>`web/src/routes/settings/forms/InstanceForm.test.tsx::a refusal is shown beside its fields, and keeps what was typed (CFG-3)` |  |
| CFG-4 | Must | `packages/server/tests/test_plugins_api.py::test_a_plugin_s_state_follows_its_instances`<br>`packages/server/tests/test_plugin_install.py::test_the_app_starts_and_lists_a_plugin_whose_import_raises`<br>`packages/server/tests/test_plugins.py::test_no_registered_plugin_is_a_stub` |  |
| CFG-5 | Must | `packages/server/tests/test_plugins_api.py::test_a_health_check_runs_on_request_and_is_kept`<br>`packages/server/tests/test_plugins_api.py::test_a_health_check_that_goes_wrong_is_a_failure`<br>`web/src/routes/settings/plugins/PluginsSection.test.tsx::an instance shows its state and last health check, and is checked again on request (CFG-5)` |  |
| CFG-6 | Must | `web/src/routes/settings/forms/InstanceForm.test.tsx::a secret says only whether it is set, and is replaced or cleared; its value is never on the page (CFG-6)`<br>`packages/server/tests/test_secrets_in_output.py::test_no_secret_reaches_any_output`<br>`packages/server/tests/test_secrets.py::test_a_copy_of_the_database_alone_reveals_no_secret` |  |
| CFG-7 | Must | `web/src/routes/settings/bookmarklet/BookmarkletSection.test.tsx::it starts from server.base_url, shows what it opens, and makes the link only when asked`<br>`packages/server/tests/test_bookmarklet.py::test_the_shared_list_refuses`<br>`web/src/routes/settings/bookmarklet/BookmarkletSection.test.tsx::an address only this computer can reach is warned about` |  |
| CFG-8 | Must | `web/src/routes/settings/sources/SourcesSection.test.tsx::the versions, the sidecar and whether there are cookies are shown in words (CFG-8)`<br>`packages/server/tests/test_youtube_settings.py::test_the_sidecars_version_is_compared_with_the_plugins`<br>`packages/server/tests/test_youtube_settings.py::test_a_refused_option_is_named_with_the_reason` |  |
| CFG-9 | Must | `packages/server/tests/test_youtube_settings.py::test_the_notice_is_the_accepted_wording`<br>`packages/server/tests/test_youtube_settings.py::test_the_server_enforces_the_notice_on_every_way_of_saving`<br>`web/src/routes/settings/sources/SourcesSection.test.tsx::no cookies file can be chosen before the notice is accepted (CFG-9)` |  |
| CFG-10 | Must | `packages/server/tests/test_diagnostics.py::test_the_api_and_doctor_give_the_same_report`<br>`packages/server/tests/test_diagnostics.py::test_only_an_administrator_reads_the_report`<br>`packages/server/tests/test_diagnostics.py::test_the_text_is_redacted_and_each_line_is_one_line`<br>`packages/server/tests/test_diagnostics.py::test_the_database_s_kind_never_shows_its_password`<br>`web/src/routes/settings/diagnostics/Report.test.tsx::the report lists each group's checks, with their status in words`<br>`web/src/routes/settings/diagnostics/Report.test.tsx::the report is copied as the server's text, or selected where there is no clipboard`<br>`e2e/tests/m7-diagnostics.spec.ts::the report shows the server's checks and copies as text` |  |
| CFG-11 | Must | `packages/server/tests/test_youtube_settings.py::test_an_unavailable_sidecar_says_so_and_which_setting_to_change`<br>`packages/server/tests/test_youtube_settings.py::test_each_missing_part_has_a_message_of_its_own`<br>`packages/server/tests/test_diagnostics.py::test_each_problem_has_its_own_message`<br>`packages/server/tests/test_diagnostics.py::test_something_not_set_up_says_what_sets_it_up` |  |
| CFG-12 | Should | `packages/server/tests/test_plugins_api.py::test_an_unused_instance_is_deleted_with_its_secrets_and_recorded`<br>`packages/server/tests/test_plugins_api.py::test_an_instance_a_library_stores_its_files_in_is_not_deleted`<br>`packages/server/tests/test_plugins_api.py::test_an_instance_a_subscription_uses_is_not_deleted`<br>`packages/server/tests/test_plugins_api.py::test_a_player_a_library_notifies_is_not_deleted_or_taken_from_it`<br>`packages/server/tests/test_plugins_api.py::test_a_deleted_player_s_deliveries_are_kept_under_its_name` |  |

## 9.13 Local import

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| IMP-1 | Must | `packages/server/tests/test_import_dir.py::test_the_scan_finds_regular_files_one_level_down`<br>`packages/server/tests/test_import_dir.py::test_the_scan_skips_links_and_special_files`<br>`packages/server/tests/test_import_dir.py::test_no_root_set_up_says_which_setting` |  |
| IMP-2 | Must | `packages/server/tests/test_import_dir.py::test_the_dry_run_reports_every_file_and_changes_nothing`<br>`packages/server/tests/test_import_dir.py::test_a_source_item_in_the_library_is_skipped`<br>`web/src/routes/ingest/ImportForm.test.tsx::a scan is the dry run: what would be imported, and why the rest is skipped (IMP-2)` |  |
| IMP-3 | Must | `packages/server/tests/test_import_dir.py::test_an_imported_file_is_published_and_the_original_kept`<br>`packages/server/tests/test_import_dir_cli.py::test_a_real_run_queues_one_job_per_file_then_nothing`<br>`web/src/routes/ingest/ImportForm.test.tsx::importing queues the files' jobs, and again queues nothing (IMP-3, IMP-5)` |  |
| IMP-4 | Must | `packages/server/tests/test_import_dir.py::test_a_file_replaced_after_the_scan_is_refused`<br>`packages/server/tests/test_import_dir.py::test_a_file_swapped_for_a_link_is_refused_and_never_followed`<br>`packages/server/tests/test_detect_import_open.py::test_a_file_swapped_for_a_symlink_after_the_scan_is_refused` |  |
| IMP-5 | Must | `packages/server/tests/test_import_dir.py::test_importing_twice_queues_nothing_the_second_time`<br>`packages/server/tests/test_import_dir.py::test_the_import_route_queues_once`<br>`packages/server/tests/test_import_dir_cli.py::test_a_real_run_queues_one_job_per_file_then_nothing` |  |

## 9.14 Command line

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| CLI-1 | Must | `packages/server/tests/test_cli.py::test_command_help_reads_no_settings`<br>`packages/server/tests/test_cli.py::test_bad_config_is_one_line`<br>`packages/server/tests/test_cli.py::test_migrate_unknown_options_are_usage_errors`<br>work package 8.1 | Partly: the help test leaves out import-dir and doctor, and nothing checks that shell completion is not offered. |
| CLI-2 | Must | `packages/server/tests/test_cli.py::test_serve_keeps_the_three_newest_backups`<br>`packages/server/tests/test_cli.py::test_serve_refuses_postgres_behind_head`<br>`packages/server/tests/test_cli.py::test_database_newer_than_this_version_is_explained` |  |
| CLI-3 | Must | `packages/server/tests/test_cli.py::test_migrate_down_refuses_a_full_reset`<br>`packages/server/tests/test_cli.py::test_postgres_migrate_down_refuses_a_full_reset`<br>`.github/workflows/ci.yml#migrations` |  |
| CLI-4 | Must | `packages/server/tests/test_cli.py::test_password_is_never_an_argument`<br>`packages/server/tests/test_cli.py::test_create_admin_with_password_stdin`<br>`packages/server/tests/test_cli.py::test_create_admin_refuses_a_second_administrator` |  |
| CLI-5 | Must | `packages/server/tests/test_cli.py::test_reset_password_with_password_stdin`<br>`packages/server/tests/test_cli.py::test_reset_password_for_an_unknown_user_exits_1`<br>`packages/server/tests/test_cli.py::test_the_admin_commands_are_audited_and_hold_no_password` |  |
| CLI-6 | Must | `packages/server/tests/test_import_dir_cli.py::test_a_folder_outside_the_roots_is_refused`<br>`packages/server/tests/test_import_dir_cli.py::test_a_real_run_queues_one_job_per_file_then_nothing`<br>`packages/server/tests/test_import_dir_cli.py::test_a_job_that_cannot_be_queued_fails_the_command_after_the_others` |  |
| CLI-7 | Must | `packages/server/tests/test_diagnostics.py::test_the_api_and_doctor_give_the_same_report`<br>`packages/server/tests/test_diagnostics.py::test_an_integration_switched_off_is_listed_as_off_and_is_no_failure`<br>`packages/server/tests/test_diagnostics.py::test_doctor_against_a_stopped_server_says_so_and_changes_nothing`<br>`packages/server/tests/test_diagnostics.py::test_doctor_creates_neither_a_database_nor_a_data_directory`<br>`packages/server/tests/test_diagnostics.py::test_doctor_reads_a_postgresql_database`<br>`packages/server/tests/test_secrets_in_output.py::test_no_secret_reaches_any_output` | No test runs `doctor` inside the container image or the Home Assistant app; the tests run the same command in the test process. |
| CLI-8 | Must | `.github/workflows/ci.yml#docker`<br>`packages/server/tests/test_cli.py::test_unwritable_data_dir_is_one_line`<br>`packages/server/tests/test_settings.py::test_config_directory_error_explains_docker`<br>work package 8.1 | Partly: the image's smoke test runs only migrate and version in the container; 8.1 runs every command natively and in the container (product owner, 2026-12-21). |

## 9.15 HTTP API

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| API-1 | Must | `.github/workflows/ci.yml#api-client`<br>`packages/server/tests/test_api.py::test_openapi_lives_under_v1`<br>`packages/server/tests/test_openapi_schema_script.py::test_prints_the_schema_app_openapi_builds`<br>work package 8.5 | Partly: the UI's typed client is held to the schema, but nothing checks that real responses match it. |
| API-2 | Must | `.github/workflows/ci.yml#openapi-diff`<br>work package 8.5 | Partly: the diff only warns, and nothing checks the changelog entry; 8.5 makes it blocking. |
| API-3 | Must | `packages/server/tests/test_api_errors.py::test_a_route_raises_a_coded_error`<br>`packages/server/tests/test_api_errors.py::test_validation_errors_name_each_field`<br>`packages/server/tests/test_api_errors.py::test_the_error_body_is_one_component_on_every_operation` |  |
| API-4 | Must | `packages/server/tests/test_api_paging.py::test_every_list_route_pages_or_is_one_api_4_returns_whole`<br>`packages/server/tests/test_api_paging.py::test_a_list_route_pages_with_limit_and_cursor`<br>`packages/server/tests/test_api_paging.py::test_bad_paging_parameters_name_the_field`<br>`packages/server/tests/test_api_paging.py::test_the_page_and_its_parameters_are_in_the_schema` | Paging is tested on a synthetic route. The first test reads the server's OpenAPI document and fails on any list route that does not page, unless it is one of the six API-4 returns whole since [#360](https://github.com/Boardtape/boardtape/issues/360). |
| API-5 | Must | `packages/server/tests/test_ingest_api.py::test_confirming_adds_the_item_once`<br>`packages/server/tests/test_ingest_tracklists_api.py::test_a_submission_sent_twice_queues_one_import`<br>`packages/server/tests/test_jobs_api.py::test_retry_is_idempotent`<br>work package 8.5 | Partly: ingest, tracklist submission and retry are checked; nothing shows that every route that queues work is idempotent. |

## 10.1 Security and privacy

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| SEC-1 | Must | `packages/server/tests/test_api_guards.py`<br>`packages/server/tests/test_ingress.py::test_a_standalone_install_refuses_framing_everywhere`<br>`packages/server/tests/test_home_assistant_sign_in.py::test_an_ingress_request_is_answered_under_any_well_formed_name` |  |
| SEC-2 | Must | `packages/server/tests/test_api.py::test_default_csp_everywhere`<br>`packages/server/tests/test_api.py::test_built_ui_has_no_inline_code_for_the_csp_to_block`<br>`packages/server/tests/test_preview_thumbnail.py::test_a_thumbnail_on_a_declared_host_is_fetched`<br>work package 8.1 | Partly: the browser tests block requests to other origins but do not fail when the UI makes one; 8.1 makes them fail (product owner, 2026-12-21). |
| SEC-3 | Must | `packages/server/tests/test_authz_coverage.py::test_every_route_is_checked_or_public`<br>`packages/server/tests/test_authz_coverage.py::test_every_checked_route_refuses_a_request_without_an_actor` |  |
| SEC-4 | Must | `packages/server/tests/test_api_guards.py::test_default_body_limit_is_one_mebibyte`<br>`packages/server/tests/test_ingest_tracklists_api.py::test_a_body_over_three_mebibytes_gets_413`<br>`packages/server/tests/test_performance_edits_api.py::test_an_upload_over_10_mib_is_refused_before_it_is_read` |  |
| SEC-5 | Must | `packages/server/tests/test_preview_thumbnail.py::test_a_thumbnail_elsewhere_is_never_requested`<br>`packages/server/tests/test_plugins_api.py::test_a_webhook_address_is_validated_on_save`<br>`packages/server/tests/test_plugin_hosts.py::test_an_undeclared_host_is_refused_before_it_is_sent`<br>`packages/server/tests/test_plugin_hosts.py::test_a_redirect_to_an_undeclared_host_is_refused_before_it_is_sent`<br>`packages/server/tests/test_plugin_hosts.py::test_the_servers_proxy_settings_are_kept`<br>`packages/server/tests/test_plugin_hosts.py::test_each_instance_has_a_client_of_its_own_that_checks_its_hosts`<br>`packages/server/tests/test_plugin_hosts.py::test_the_youtube_source_declares_youtube_its_sidecar_and_its_proxy`<br>`packages/server/tests/test_plugin_hosts.py::test_the_webhook_player_declares_its_urls_host`<br>`packages/server/tests/test_plugin_hosts.py::test_the_music_assistant_player_declares_its_urls_host` | The core checks every request a plugin sends through the client the server gives it (ADR-0028). A plugin's own connections, such as yt-dlp's and the Music Assistant WebSocket, are declared but not checked, as SEC-5 says since [#364](https://github.com/Boardtape/boardtape/issues/364); SECURITY.md names them. |
| SEC-6 | Must | `packages/server/tests/test_default_instances.py::test_startup_makes_no_request_builds_no_plugin_and_runs_no_health_check`<br>work package 8.5 | Partly: only startup is shown to make no outbound request; 8.5 adds a test that nothing else does until it is asked to (product owner, 2026-12-21). |
| SEC-7 | Must | `packages/server/tests/test_secrets_in_output.py::test_no_secret_reaches_any_output`<br>`packages/server/tests/test_engine.py::test_query_parameters_reach_no_log_or_error`<br>`packages/server/tests/test_diagnostics.py::test_the_text_is_redacted_and_each_line_is_one_line` |  |
| SEC-8 | Must | `packages/server/tests/test_pipeline.py::test_hostile_metadata_cannot_lead_a_write_out_of_the_library`<br>`packages/server/tests/test_pipeline.py::test_a_file_outside_the_job_s_directory_is_never_read`<br>`packages/server/tests/test_layout.py::test_random_hostile_values_always_give_a_valid_path` |  |
| SEC-9 | Must | `packages/server/tests/test_private_files.py::test_sqlite_fills_a_private_file_and_keeps_its_mode`<br>`packages/server/tests/test_secrets.py::test_the_key_is_private_whatever_the_umask`<br>`packages/server/tests/test_cli.py::test_serve_backs_up_a_sqlite_database_behind_head_then_migrates` |  |
| SEC-10 | Must | work package 8.4<br>work package 8.2 | 8.4's review of the documentation is the check, recorded at 8.2 with the manual checks (product owner, 2026-12-21). |

## 10.2 Web UI

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| UI-1 | Must | `.github/workflows/ci.yml#lint`<br>`web/src/App.test.tsx::the theme follows the system until the user picks light or dark, which is remembered`<br>work package 8.1 | Partly: the lint job checks the pinned brand copy and the test checks the theme choice; nothing checks the palette, the square geometry or where the accent is used. |
| UI-2 | Must | `e2e/tests/ui3-ha7-targets-and-theme.spec.ts::standalone, every pointer target is at least 44 by 44 pixels`<br>`web/src/components/components.test.tsx::the table is a table, with each cell's column name for the stacked layout`<br>work package 8.1 | Partly: no test draws each screen at 360 pixels and checks that nothing scrolls sideways; 8.1 runs the browser tests at 360 pixels. |
| UI-3 | Must | `web/src/a11y.test.tsx`<br>`e2e/tests/ui3-ha7-targets-and-theme.spec.ts::standalone, every pointer target is at least 44 by 44 pixels`<br>release check 5<br>work package 8.1 | Partly: no test covers reduced motion or checks that live job updates leave focus alone. |
| UI-4 | Must | `.github/workflows/ci.yml#e2e`<br>work package 8.1 | Partly: the e2e job runs only desktop Chromium; work package 8.1 adds Firefox and WebKit. |
| UI-5 | Must | `web/src/App.test.tsx::the root opens the Archive once signed in, and each screen has its own address`<br>`web/src/App.test.tsx::a reload opens the screen in the address`<br>`web/src/App.test.tsx::an unknown address shows the not-found page inside the shell` |  |
| UI-6 | Must | `web/src/components/components.test.tsx::the confirm dialog says what happens to files, starts on Cancel, and gives focus back`<br>`web/src/routes/archive/PerformanceTrash.test.tsx::Delete asks first, and says what happens to the files (REC-7)`<br>`web/src/routes/settings/subscriptions/SubscriptionsSection.test.tsx::delete asks first, says what is kept, and Cancel keeps the subscription (SUB-4, UI-6)` |  |
| UI-7 | Must | `packages/server/tests/test_engine.py::test_utc_datetime_reads_back_aware_in_utc_on_sqlite`<br>`packages/server/tests/test_engine.py::test_utc_datetime_refuses_naive_values`<br>work package 7.21 | Partly: only UTC storage is tested; no screen names a time's zone on hover yet. That comes with 7.21 (#359), which the product owner added to M7 on 2026-12-21. |
| UI-8 | Should | work package 8.7 | No check of the bundle's size, and none in CI: a deferred Should, listed in the release notes at 8.7 (PRD 11.3; product owner, 2026-12-21). |

## 10.3 Performance and reliability

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| PERF-1 | Must | `packages/server/tests/test_events.py::test_a_job_change_reaches_an_open_stream`<br>`packages/server/tests/test_serve_jobs.py::test_a_queued_job_runs_at_once_and_its_changes_reach_the_event_bus`<br>`web/src/routes/activity/ActivityScreen.test.tsx::a job event updates its row live, and a new job appears at the top, each once` |  |
| PERF-2 | Must | `packages/server/tests/test_job_worker.py::test_progress_is_coalesced_and_written_within_two_seconds`<br>`packages/server/tests/test_events.py::test_changes_waiting_behind_a_slow_reader_collapse_to_the_latest` |  |
| PERF-3 | Must, provisional | release check 4<br>work package 8.3 | Partly: measured by a beta tester with scripts/measure_performance.py (7.11, pull request 352); its test runs it in CI once that merges. |
| PERF-4 | Must, provisional | release check 4<br>work package 8.3 | Partly: measured with scripts/measure_performance.py (7.11, pull request 352) on amd64 and arm64. |
| PERF-5 | Must | `packages/server/tests/test_settings.py::test_work_dir_defaults_to_work_in_the_data_dir`<br>`.github/workflows/ci.yml#docker`<br>work package 8.1 | Partly: downloads go to the work directory on disk, but no test runs a download larger than memory; 8.1 adds one (product owner, 2026-12-21). |
| PERF-6 | Must | `packages/server/tests/test_youtube_runner.py::test_too_little_free_space_fails_before_yt_dlp_runs`<br>`packages/server/tests/test_youtube_runner.py::test_free_space_needed`<br>`packages/server/tests/test_pipeline.py::test_a_full_library_fails_the_download_before_the_source_runs`<br>`packages/server/tests/test_pipeline.py::test_a_library_with_room_passes_the_check`<br>`packages/server/tests/test_pipeline.py::test_the_library_space_a_download_needs`<br>`packages/server/tests/test_pipeline.py::test_a_library_that_cannot_say_its_free_space_is_logged_and_passed` | The library's free space is read for a storage in a local folder, as the built-in local storage is; for any other, the job logs that it did not check, and goes on (#358). |
| REL-1 | Must | `packages/server/tests/test_job_worker.py::test_a_killed_workers_job_is_reclaimed_exactly_once`<br>`packages/server/tests/test_job_backend.py::test_concurrent_leasers_never_take_the_same_job`<br>`packages/server/tests/test_job_backend.py::test_a_running_job_is_not_leased_again_before_its_lease_runs_out` |  |
| REL-2 | Must | `packages/server/tests/test_job_worker.py::test_a_transient_failure_is_retried_with_backoff_up_to_five_attempts`<br>`packages/server/tests/test_job_worker.py::test_a_permanent_failure_is_not_retried`<br>`packages/server/tests/test_job_backend.py::test_retry_a_failed_job` |  |
| REL-3 | Must | `packages/server/tests/test_job_worker.py::test_shutdown_cancels_after_the_grace_and_the_job_runs_on_the_next_start`<br>`packages/server/tests/test_job_worker.py::test_shutdown_waits_for_a_job_that_finishes_within_the_grace`<br>`packages/server/tests/test_pipeline.py::test_a_clean_shutdown_leaves_a_running_step_s_performance_as_it_was` |  |

## 10.4 Operations

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| OPS-1 | Must | `.github/workflows/ci.yml#compose`<br>`.github/workflows/ci.yml#package`<br>release check 6<br>release check 8<br>work package 8.4 | Partly: the image and Compose routes run in CI and PyPI only as a wheel build; the documented steps come with 8.4 and the Home Assistant app with 7.9. |
| OPS-2 | Must | `packages/server/tests/test_server_log.py::test_every_line_serve_writes_to_standard_output_parses`<br>`packages/server/tests/test_server_log.py::test_the_two_formats`<br>`packages/server/tests/test_server_log.py::test_a_job_s_id_is_its_logger_s_or_the_context_s` |  |
| OPS-3 | Must | `packages/server/tests/test_serve_jobs.py::test_health_reports_the_database_the_worker_and_the_scheduler`<br>`packages/server/tests/test_serve_jobs.py::test_health_is_degraded_when_the_worker_has_stopped`<br>`.github/workflows/ci.yml#docker` |  |
| OPS-4 | Must | work package 8.4 | No test restores a data directory and shows that nothing needs repair. |
| OPS-5 | Must | release check 7<br>`packages/server/tests/test_migrations.py::test_up_down_up_and_no_drift`<br>work package 7.8 | Partly: migrations from the 0000 baseline are tested; an upgrade of a real 0.1.0a1 install is release check 7, after 7.8's squash. |
| OPS-6 | Must | `.github/workflows/ci.yml#compose`<br>work package 8.4<br>work package 8.5 | Partly: the Compose smoke test covers the library and data mounts, but never starts the sidecar profile; 8.5 starts it (product owner, 2026-12-21). |

## 10.5 Documentation

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| DOC-1 | Must | work package 8.4<br>work package 7.9<br>work package 8.2 | 8.4's review of the documentation is the check, recorded at 8.2 with the manual checks (product owner, 2026-12-21). |
| DOC-2 | Must | work package 8.4<br>work package 8.2 | 8.4's review of the documentation is the check, recorded at 8.2 with the manual checks (product owner, 2026-12-21). |
| DOC-3 | Must | work package 8.4<br>work package 8.2 | 8.4's review of the documentation is the check, recorded at 8.2 with the manual checks (product owner, 2026-12-21). |
| DOC-4 | Should | work package 8.4<br>work package 8.2 | 8.4's review of the documentation is the check, recorded at 8.2 with the manual checks (product owner, 2026-12-21). |

## Install and run

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| HA-1 | Must | work package 7.9<br>release check 8 |  |
| HA-2 | Must | work package 7.9<br>release check 8 |  |
| HA-3 | Must | `web/src/routes/settings/libraries/LibrariesSection.test.tsx::inside Home Assistant the first library is made here, with no folder offered while none is known (HA-3)`<br>`e2e/tests/m7-libraries.spec.ts::inside Home Assistant, Ingest leads from no library to a first one`<br>work package 7.9 | Partly: the first library can be made inside Home Assistant, but the shared media folder is not yet offered by default (7.9). |
| HA-4 | Must | work package 7.9 |  |
| HA-5 | Must | work package 7.9<br>release check 8 |  |
| HA-6 | Must | work package 7.9 |  |

## Inside Home Assistant

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| HA-7 | Must | `e2e/tests/ui3-ha7-targets-and-theme.spec.ts::inside Home Assistant, targets, contrast and shapes hold in light, dark and custom themes`<br>`web/src/lib/home-assistant-theme.test.ts::a change to Home Assistant's <html> style or colour scheme is noticed`<br>release check 8 |  |
| HA-8 | Must | `packages/server/tests/test_home_assistant_sign_in.py::test_a_first_visit_creates_the_boardtape_user`<br>`packages/server/tests/test_home_assistant_sign_in.py::test_a_non_administrator_is_refused_by_the_api`<br>`packages/server/tests/test_events.py::test_a_stream_ends_with_reconnect_within_four_minutes` |  |
| HA-9 | Must | `packages/server/tests/test_home_assistant_sign_in.py::test_identity_headers_from_another_peer_sign_no_one_in`<br>`packages/server/tests/test_ingress.py::test_valid_headers_from_any_other_peer_get_the_standalone_treatment`<br>`packages/server/tests/test_home_assistant_sign_in.py::test_outside_app_mode_the_headers_sign_no_one_in`<br>`packages/server/tests/test_ingress.py::test_x_forwarded_prefix_alone_is_an_ingress_request`<br>`packages/server/tests/test_ingress.py::test_malformed_ingress_headers_get_the_standalone_treatment`<br>`packages/server/tests/test_ingress.py::test_a_repeated_ingress_header_gets_the_standalone_treatment`<br>`packages/server/tests/test_home_assistant_sign_in.py::test_a_prefix_home_assistant_would_not_send_signs_no_one_in` | The prefix headers as ADR-0029 decides: `X-Forwarded-Prefix` alone or with an equal `X-Ingress-Path`; `X-Ingress-Path` alone, two different values, or a repeated or malformed one get the standalone treatment. |
| HA-10 | Should | work package 7.18 |  |

## Bookmarklet with Home Assistant

| Requirement | Priority | Checks | Note |
|---|---|---|---|
| HA-11 | Must | `e2e/tests/m7-bookmarklet.spec.ts::inside Home Assistant, the bookmarklet opens Home Assistant's own address, and Ingest reads the export there`<br>`e2e/tests/m7-bookmarklet.spec.ts::inside Home Assistant, an export its sign-in dropped is explained once, and Back leaves`<br>`web/src/App.home-assistant.test.tsx::a bookmarklet's address opens Ingest, leaves no entry of its own, and says once that signing in dropped the export` |  |
| HA-12 | Must | `packages/server/tests/test_bookmarklet.py::test_a_refused_address_names_its_parameter`<br>`clients/bookmarklet/test/build.test.mjs::the shared list: each refused address builds nothing`<br>`web/src/App.home-assistant.test.tsx::the bookmarklet is made for Home Assistant's address and its panel's path` |  |
| HA-13 | Must | `.github/workflows/ci.yml#lint`<br>`web/src/lib/home-assistant-theme.test.ts::the list names a frontend release and kinds the reader knows` |  |
