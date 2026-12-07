# Intent: item takeover

`kraft item takeover` lets a person open a stopped item's agent session
on their own terminal, in the item's worktree, and hand the item back when they
exit. A takeover is a lock on the item's row held by the CLI's own process; it
inserts no worker session, and it never changes the item's status.

## REQ takeover-refuses-what-it-cannot-run-locally

IF an item is not paused or needs_human, runs in a sandbox, ran its step on a
remote worker, uses a harness with no `interactive:` block, has no agent
session in a step of its current node (a judge's or a gate reviewer's doesn't
count), has several agent tasks side by side in the
step, or has no worktree on disk, THEN the system SHALL refuse the takeover and take no lock.
enforced-by: tests/test_takeover.py::test_prepare_refuses[wrong-status], tests/test_takeover.py::test_prepare_refuses[sandboxed], tests/test_takeover.py::test_prepare_refuses[remote], tests/test_takeover.py::test_prepare_refuses[no-interactive-block], tests/test_takeover.py::test_prepare_refuses[acp-without-interactive], tests/test_takeover.py::test_prepare_refuses[no-session], tests/test_takeover.py::test_prepare_refuses[only-the-judge-ran], tests/test_takeover.py::test_prepare_refuses[at-a-reviewed-gate], tests/test_takeover.py::test_prepare_refuses[several-tasks], tests/test_takeover.py::test_prepare_refuses[no-worktree]
origin: src/kraft/takeover.py §prepare

## REQ takeover-refuses-while-something-else-drives-the-worktree

IF a person already has the session open, a worker session or the item's walk
is still stopping, the start queue has claimed the item, an escalation
turn is running, or another in-place item is working in the same checkout
or is taken over,
THEN the system SHALL refuse the takeover and take no lock.
enforced-by: tests/test_takeover.py::test_prepare_refuses[already-live], tests/test_takeover.py::test_prepare_refuses[live-worker], tests/test_takeover.py::test_prepare_refuses[walk-running], tests/test_takeover.py::test_prepare_refuses[start-queue], tests/test_takeover.py::test_prepare_refuses[escalation], tests/test_takeover.py::test_prepare_refuses_a_checkout_another_item_uses[its-agent-works], tests/test_takeover.py::test_prepare_refuses_a_checkout_another_item_uses[a-person-took-it-over]
origin: src/kraft/takeover.py §prepare

## REQ takeover-lock-goes-to-one-of-two-concurrent-callers

WHEN two takeovers of one item start at once, the system SHALL give the lock to
exactly one of them.
enforced-by: tests/test_takeover.py::test_only_one_of_two_concurrent_prepares_wins
origin: src/kraft/takeover.py §prepare

## REQ takeover-forks-the-paused-session

WHEN the item's task has a paused session to continue, the system SHALL start
the person's session as a fork of it (under an id Kraft minted, for an agent that
takes one), and otherwise SHALL start a fresh session.
enforced-by: tests/test_takeover.py::test_prepare_forks_the_paused_session, tests/test_takeover.py::test_prepare_starts_fresh_when_nothing_is_resumable, tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[forks], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[fresh], tests/test_harnesses_interactive.py::test_interactive_argv_for_codex[forks], tests/test_harnesses_interactive.py::test_interactive_argv_for_codex[fresh], tests/test_takeover.py::test_prepare_forks_a_codex_session_and_names_no_session_id
origin: src/kraft/takeover.py §prepare

## REQ takeover-opens-an-acp-session-in-the-agents-own-cli

WHEN the item's task ran on a `kind: acp` harness whose entry declares
`interactive:`, the system SHALL start the person's session in the agent's own
CLI, resuming the session id Kraft's ACP client logged, outside that client
and its permission gate, and SHALL record the new session for the next resume
as it does for a `kind: cli` harness.
enforced-by: tests/test_takeover.py::test_prepare_forks_an_acp_session_in_the_agents_own_cli[claude-acp], tests/test_takeover.py::test_prepare_forks_an_acp_session_in_the_agents_own_cli[pi-acp], tests/test_takeover_release.py::test_release_records[acp-forked-and-written], tests/test_takeover_release.py::test_release_records[pi-acp-forked-and-written], tests/test_takeover_release.py::test_release_records[pi-acp-quit-before-a-turn], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[acp-forks], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[pi-acp-forks], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[pi-acp-fresh], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[opencode-acp], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[opencode-acp], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[goose-acp], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[goose-acp], tests/test_harnesses_interactive.py::test_interactive_argv_for_claude[cline-acp], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[cline-acp], tests/acp/test_entry.py::test_an_acp_entry_takes_an_interactive_block_for_takeover
origin: src/kraft/harness.py §Harness._from_acp

## REQ takeover-frees-a-lock-whose-cli-is-gone

IF neither a lock's CLI process nor its agent process is running when it is next
checked, and the agent is not marked as starting, THEN the system SHALL release
the lock before answering.
enforced-by: tests/test_takeover_release.py::test_live_releases_a_stale_lock, tests/api/test_lifecycle_takeover.py::test_a_stale_lock_is_released_by_the_next_door, tests/test_takeover_release.py::test_lock_live[cli-and-agent-both-gone], tests/test_takeover_release.py::test_live_sweeps_a_lock_only_when_the_cli_and_the_agent_are_gone[cli-and-agent-both-gone]
origin: src/kraft/takeover.py §live

## REQ takeover-records-the-session-only-when-it-was-written

WHEN a takeover that resumed a paused session ends after its agent started, the
system SHALL record the id of the session the person used on the paused
session's row, and otherwise SHALL record nothing. A fork needs no recorded agent pid:
its session file under the fresh token shows it ran.
enforced-by: tests/test_takeover_release.py::test_release_records[forked-and-written], tests/test_takeover_release.py::test_release_records[forked-but-quit-before-a-turn], tests/test_takeover_release.py::test_release_records[fresh], tests/test_takeover_release.py::test_release_records[forked-agent-never-started], tests/test_takeover_release.py::test_release_records[forked-agent-pid-never-written]
origin: src/kraft/takeover.py §release

## REQ takeover-records-a-codex-fork-only-when-exactly-one-rollout-matches

WHEN a takeover that forked a Codex session ends after its agent started, the
system SHALL record the session of the one rollout whose `forked_from_id` is the
forked session, whose `cwd` is the item's worktree and whose start lies between
the lock and the release, and otherwise SHALL record nothing and warn why (that the
agent did not start when it never did, that it wrote no session when it ran, which Codex does as soon as the fork opens, or what the lookup lacked to match on).
enforced-by: tests/test_takeover_lookup.py::test_codex_rollout[one-match], tests/test_takeover_lookup.py::test_codex_rollout[no-rollout], tests/test_takeover_lookup.py::test_codex_rollout[agent-never-started], tests/test_takeover_lookup.py::test_codex_rollout[two-matches], tests/test_takeover_lookup.py::test_codex_rollout[before-the-window], tests/test_takeover_lookup.py::test_codex_rollout[after-the-window], tests/test_takeover_lookup.py::test_codex_rollout[no-forked-from-id], tests/test_takeover_lookup.py::test_codex_rollout[forked-from-another-session], tests/test_takeover_lookup.py::test_codex_rollout[another-folder], tests/test_takeover_lookup.py::test_codex_rollout[empty-cwd-is-not-the-servers-folder], tests/test_takeover_lookup.py::test_codex_rollout_says_what_it_lacks_to_match_on[no-source-id], tests/test_takeover_lookup.py::test_codex_rollout_says_what_it_lacks_to_match_on[no-cwd], tests/test_takeover_lookup.py::test_codex_rollout_says_what_it_lacks_to_match_on[no-since], tests/test_takeover_lookup.py::test_codex_rollout_says_what_it_lacks_to_match_on[no-until], tests/test_takeover_release.py::test_release_records_the_codex_fork_its_rollout_names[one-fork-found], tests/test_takeover_release.py::test_release_records_the_codex_fork_its_rollout_names[closed-before-codex-wrote-a-file], tests/test_takeover_release.py::test_release_records_the_codex_fork_its_rollout_names[two-forks], tests/test_takeover_release.py::test_release_of_a_codex_takeover_whose_agent_never_started_says_so[spawn-failed-after-the-starting-marker], tests/test_takeover_release.py::test_release_of_a_codex_takeover_whose_agent_never_started_says_so[cli-never-got-as-far-as-the-marker], tests/test_takeover_release.py::test_a_resume_after_a_codex_takeover_continues_the_fork, tests/test_takeover_release.py::test_a_second_codex_takeover_forks_the_first_fork_and_finds_the_second, tests/test_takeover_codex.py::test_real_codex_fork_is_found_by_its_rollout
origin: src/kraft/takeover_lookup.py §codex_rollout

## REQ takeover-keeps-a-lock-while-the-agent-may-still-write

WHILE a takeover's agent process is running, or the CLI marked it starting and
never recorded its pid, the system SHALL keep the lock when the sweep checks it.
enforced-by: tests/test_takeover_release.py::test_lock_live[agent-outlives-the-cli], tests/test_takeover_release.py::test_lock_live[agent-may-be-starting], tests/test_takeover_release.py::test_live_sweeps_a_lock_only_when_the_cli_and_the_agent_are_gone[agent-outlives-the-cli], tests/test_takeover_release.py::test_live_sweeps_a_lock_only_when_the_cli_and_the_agent_are_gone[agent-may-be-starting]
origin: src/kraft/takeover.py §is_held

## REQ takeover-release-refuses-while-the-agent-runs

IF a takeover is released while its agent process is running, THEN the system
SHALL refuse with 409 and keep the lock.
enforced-by: tests/test_takeover_release.py::test_release_refuses_while_the_agent_runs, tests/api/test_lifecycle_takeover.py::test_delete_is_a_409_while_the_agent_runs
origin: src/kraft/takeover.py §release

## REQ takeover-continues-an-agent-that-cannot-fork-in-place

WHEN an agent's interactive block sets fork to false and the item has a paused
session to continue, the system SHALL start the agent on the worker's own
session, and on release SHALL record that same provider id so the next resume
tells the agent a person worked there.
enforced-by: tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[claude], tests/test_takeover_release.py::test_release_of_an_in_place_takeover_records_the_workers_own_session_and_the_note_fires
origin: src/kraft/takeover.py §prepare

## REQ takeover-opens-opencode-amp-and-antigravity-on-the-workers-session

WHEN the item's task ran on opencode, Amp or Antigravity, the system SHALL open
the person's session on the worker's own session (`opencode --session`,
`amp threads continue`, `agy --conversation`), because those agents cannot fork,
and SHALL NOT pass a headless flag.
enforced-by: tests/test_harnesses_interactive.py::test_interactive_argv_for_agents_that_continue_in_place[opencode], tests/test_harnesses_interactive.py::test_interactive_argv_for_agents_that_continue_in_place[amp], tests/test_harnesses_interactive.py::test_interactive_argv_for_agents_that_continue_in_place[agy], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[opencode-id-on-the-row], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[amp-id-on-the-row], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[agy-id-on-the-row], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[opencode-id-from-the-log], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[amp-id-from-the-log], tests/test_takeover.py::test_prepare_continues_the_workers_session_in_place_when_the_agent_cannot_fork[agy-id-from-the-log]
origin: src/kraft/harnesses/opencode.yaml

## REQ takeover-releases-a-pre-upgrade-lock-as-v1-did

WHEN a lock taken before the in-place flag existed is released, the system SHALL
treat the lock's token as the provider id.
enforced-by: tests/test_takeover_release.py::test_a_lock_taken_before_the_upgrade_is_released_as_v1_did
origin: src/kraft/takeover.py §release

## REQ takeover-warns-before-an-in-place-resume

WHEN the CLI starts an agent that cannot fork on a resumed session, the system
SHALL tell the person, before the agent starts, that they will continue the
worker's own conversation.
enforced-by: tests/cli/test_item_takeover.py::test_takeover_warns_before_it_continues_the_workers_session_in_place, tests/cli/test_item_takeover.py::test_takeover_of_an_in_place_agent_with_nothing_to_resume_does_not_warn
origin: src/kraft/cli/item.py §_cmd_takeover

## REQ takeover-schema-refuses-an-interactive-block-it-cannot-run

IF an interactive block sets fork to false together with lookup or session_file,
or leaves fork true with neither, or names a lookup that does not exist, or sets
config_dir to anything but private, or to private in a file with no config_dir of
its own, THEN the system SHALL refuse the harness file.
enforced-by: tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[no-fork-takes-no-lookup], tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[no-fork-takes-no-session-file], tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[a-fork-needs-a-lookup], tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[unknown-lookup], tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[glob-needs-its-pattern], tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[private-config-needs-a-config-dir], tests/test_harnesses_interactive.py::test_a_malformed_interactive_block_is_refused[config-dir-only-takes-private], tests/test_harnesses_interactive.py::test_a_private_config_dir_resolves_when_the_file_has_one
origin: src/kraft/harness.py §_interactive

## REQ takeover-warns-of-what-the-next-run-would-trip-over

WHEN a takeover ends, the system SHALL warn of uncommitted changes, of a HEAD
off the item's branch, and of a branch that no longer descends from where it
was.
enforced-by: tests/test_takeover_release.py::test_release_warns[uncommitted], tests/test_takeover_release.py::test_release_warns[other-branch], tests/test_takeover_release.py::test_release_warns[rewritten]
origin: src/kraft/takeover.py §release

## REQ takeover-holds-every-door-but-pause

WHILE a person has the item's session open, the system SHALL refuse every verb
that acts on the item except pause.
enforced-by: tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[resume], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[retry], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[skip], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[escalate], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[budget_raise], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[rerun_ci], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[cancel], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[complete], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[approve], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[reject], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[abandon], tests/api/test_lifecycle_takeover.py::test_a_door_refuses_while_a_person_has_the_session[unblock], tests/api/test_lifecycle_takeover.py::test_a_patch_of_what_the_session_runs_under_refuses[set-chain], tests/api/test_lifecycle_takeover.py::test_a_patch_of_what_the_session_runs_under_refuses[set-overrides], tests/api/test_lifecycle_takeover.py::test_a_patch_of_what_the_session_runs_under_refuses[set-policy], tests/api/test_lifecycle_takeover.py::test_pause_still_answers_as_it_did
origin: src/kraft/api/deps.py §refuse_if_taken_over

## REQ takeover-keeps-agents-out-of-the-worktree

WHILE a person has the item's session open, the system SHALL NOT dispatch an
automatic escalation, a gate's agent review or a gate's reply agent into the
item.
enforced-by: tests/test_auto_escalate_delay.py::test_tick_dispatches_a_needs_human_item_once_its_delay_has_elapsed[taken-over], tests/executor/test_gates_follow_up.py::test_a_gate_review_stands_aside_while_a_person_has_the_session, tests/executor/test_gates_follow_up.py::test_a_follow_up_runs_what_the_walk_runs_where_it_stopped[taken-over]
origin: src/kraft/auto_escalate_delay.py §tick

## REQ takeover-is-a-local-persons-door

IF the caller of a takeover route is a worker session or is not on the machine
Kraft runs on, THEN the system SHALL refuse it.
enforced-by: tests/api/test_lifecycle_takeover.py::test_takeover_refuses_a_non_local_peer, tests/api/test_lifecycle_takeover.py::test_takeover_refuses_a_worker_session[post], tests/api/test_lifecycle_takeover.py::test_takeover_refuses_a_worker_session[delete], tests/cli/test_item_takeover.py::test_takeover_refused_inside_a_worker
origin: src/kraft/api/routes/lifecycle.py §_takeover_caller

## REQ takeover-child-runs-without-the-workers-identity

WHEN the CLI runs the agent for a takeover, the system SHALL remove
`KRAFT_WORK_ITEM_ID`, `KRAFT_SESSION_ID` and `KRAFT_PERMISSION_FAIL_CLOSED` from
the agent's environment and SHALL release the lock when the agent cannot be
started.
enforced-by: tests/cli/test_item_takeover.py::test_takeover_strips_worker_env_from_the_child, tests/cli/test_item_takeover.py::test_takeover_releases_when_the_child_fails
origin: src/kraft/cli/item.py §_cmd_takeover

## REQ takeover-resume-continues-the-persons-fork-with-a-note

WHEN a paused task whose row carries a takeover's session resumes, the system
SHALL resume that session and SHALL tell the agent a person worked in it.
enforced-by: tests/executor/test_steer_targets.py::test_a_paused_agent_task_resumes_its_own_session[a-takeover-left-one]
origin: src/kraft/executor/dispatch.py §_resumable_session

## REQ takeover-shows-on-every-surface

IF a person holds a live takeover lock on an item, THEN the board list, the item
detail and its children SHALL show it as `taken_over` with `takeover.since` and
no actions, AND a dead lock SHALL show the stored badge.
enforced-by: tests/api/test_board_display.py::test_a_takeover_shows_on_the_list_and_the_detail[live], tests/api/test_board_display.py::test_a_takeover_shows_on_the_list_and_the_detail[dead], tests/test_start_queue.py::test_tick_releases_a_takeover_whose_cli_is_gone[dead]
origin: src/kraft/takeover.py §lock_live

## REQ takeover-gives-a-private-agent-a-config-folder-of-its-own

WHEN an agent's interactive block sets config_dir to private, the system SHALL
point the person's agent at a folder, named by the takeover's token, under the
item's run folder that holds the harness's config files and a link to the shared
chat store only, and SHALL NOT write the shared config folder. IF that folder
cannot be made, the system SHALL end the takeover, clearing the lock and recording
that it ended.
enforced-by: tests/test_takeover.py::test_prepare_of_cursor_gives_the_person_a_private_config_folder, tests/test_takeover.py::test_a_failed_private_folder_clears_the_lock_and_ends_the_takeover, tests/test_takeover.py::test_prepare_clears_a_crashed_takeovers_stale_folder_first
origin: src/kraft/takeover.py §_private_config

## REQ takeover-release-removes-the-private-config-folder

WHEN a takeover that had a private config folder ends, the system SHALL remove
that takeover's own folder, unlinking the chat store link without following it,
and SHALL NOT remove the folder of a newer takeover that has since taken the lock.
enforced-by: tests/test_takeover_release.py::test_release_removes_the_private_config_and_never_follows_its_link, tests/test_takeover_release.py::test_a_stale_release_removes_its_own_private_config_and_leaves_a_newer_takeovers
origin: src/kraft/takeover.py §release

## REQ takeover-warns-of-a-hook-command-cursor-would-deny

WHEN a takeover starts on an agent with a permission hook and Kraft's entry in the
worktree names a host interpreter that no longer exists, the system SHALL warn the
person before the agent starts.
enforced-by: tests/test_takeover.py::test_prepare_warns_of_a_broken_cursor_hook, tests/adapters/test_hook_install.py::test_broken_cursor_hook[interpreter-gone], tests/cli/test_item_takeover.py::test_takeover_prints_the_begin_warnings_before_the_agent_starts
origin: src/kraft/adapters/hook_install.py §broken_cursor_hook
