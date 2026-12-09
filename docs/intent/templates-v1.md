# Intent: template schema v1

Intended behaviour for the V1 template system. This is a deliberate breaking
change from the legacy hook-and-`gate_after` format. `enforced-by:` names the
test that pins each requirement.

## REQ template-v1-is-not-backward-compatible

The system SHALL accept only the V1 template schema and SHALL NOT preserve
compatibility with legacy hook bindings or `gate_after` chains.
enforced-by: tests/api/test_templates_inspection.py::test_a_legacy_gate_after_chain_does_not_resolve, tests/api/test_templates_inspection.py::test_a_legacy_home_starts_degraded_and_names_the_update_command
origin: src/kraft/templates/library.py §is_pre_v1 -- a legacy chain does not resolve and a pre-V1 home is refused, never converted. The legacy loader is gone (`registry.yaml`, `load_templates`, the registry routes and the legacy `GET /templates`); `is_pre_v1` is how an old home is still recognised.

## REQ major-update-replaces-incompatible-template-config

When an update crosses a major version with an incompatible template schema,
the update SHALL install the new version's template configuration rather than
continue to use the incompatible configuration.
enforced-by: tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[flag], tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[prompt], tests/test_update.py::test_an_update_leaves_a_v1_home_alone, tests/test_update.py::test_a_major_update_keeps_the_policy_values_v1_still_has, tests/test_update.py::test_a_major_update_reports_each_policy_key_it_drops, tests/cli/test_admin_update.py::test_replace_pre_v1_config_carries_machine_config_and_installs_v1_harnesses
origin: src/kraft/cli/admin.py §replace_pre_v1_config -- "incompatible" is a pre-V1 home (`templates.library.is_pre_v1`: a `registry.yaml` and no `library.yaml`), the one incompatible schema that exists. The machine's own files (`MACHINE_CONFIG`) are carried across; `policy.yaml` starts from the V1 seed and keeps the operator's value for every key V1 still has, printing each dropped key (`policy.CarriedPolicy`); the rest is the bundled V1 configuration.

## REQ major-update-requires-explicit-acceptance

Before replacing configuration for an incompatible major update, the update
command SHALL warn about the breaking change and require explicit acceptance;
the `-y` option MAY provide that acceptance for non-interactive use.
enforced-by: tests/test_update.py::test_the_major_update_warns_before_it_asks, tests/test_update.py::test_major_update_without_acceptance_changes_nothing[no], tests/test_update.py::test_major_update_without_acceptance_changes_nothing[enter], tests/test_update.py::test_major_update_without_acceptance_changes_nothing[no-terminal], tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[prompt], tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[flag]

## REQ major-update-preserves-replaced-configuration

Before an incompatible major update replaces template configuration, the system
SHALL create a recoverable backup of the configuration it replaces.
enforced-by: tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[flag], tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[prompt], tests/test_update.py::test_a_crash_between_the_swap_renames_is_finished_not_reseeded[start], tests/test_update.py::test_a_crash_between_the_swap_renames_is_finished_not_reseeded[update], tests/test_update.py::test_a_staging_dir_no_update_finished_writing_is_never_installed
origin: src/kraft/cli/admin.py §finish_interrupted_update -- Kraft-cttgx: the staged home is marked complete before the old one moves, so a crash between the two renames is finished by the next start or update, never seeded over.

## REQ migration-helper-is-not-guaranteed

The system MAY provide a migration helper for a major template-schema change,
but the availability of such a helper SHALL NOT be required for the update.
enforced-by: tests/test_update.py::test_major_update_requires_acceptance_and_makes_backup[flag]
origin: src/kraft/cli/admin.py §replace_pre_v1_config -- no helper is offered: the update completes, and a legacy chain is left in the backup rather than converted.

## REQ template-library-has-shared-components-and-chain-files

The template directory SHALL contain one `library.yaml` for reusable tasks,
steps, nodes, and named steering profiles, and one selectable chain per file
under `chains/`.
enforced-by: tests/templates/test_library.py::test_from_yaml_dir_loads_components_and_one_chain_per_file, tests/templates/test_library.py::test_each_chain_file_is_one_selectable_chain, tests/templates/test_library.py::test_two_chain_files_claiming_one_id_is_an_error_naming_both, tests/templates/test_materialization.py::test_the_seed_is_a_library_file_and_one_chain_per_file
origin: config/library.yaml -- The four pins here are the whole sentence ("one `library.yaml`" plus "one selectable chain per file"), and they are left exactly as they were. A fifth entry here for `test_the_seeded_harnesses_yaml_loads_and_covers_the_seeded_library` was removed again: that test verifies harness-profile coverage, which is a different sentence, and a pin claiming more than its test proves is worse than an honest gap. It is pinned where it belongs, under `harness-profile-has-safe-instance-configuration`. This requirement says nothing about `harnesses.yaml`, and should not.

## REQ registry-is-not-a-task-configuration-source

The system SHALL NOT use `registry.yaml` as a source of agent, subprocess,
forge, or built-in task configuration; those definitions SHALL live in typed
templates.
enforced-by: tests/api/test_templates_inspection.py::test_a_registry_beside_the_library_configures_no_task, tests/templates/test_materialization.py::test_task_configuration_resolves_from_the_library_alone, tests/templates/test_materialization.py::test_the_seed_ships_no_legacy_configuration
origin: src/kraft/templates/__init__.py -- the registry loader is gone:, its routes and the seed's `registry.yaml`: a daemon with a `registry.yaml` beside its library neither loads nor reports it, and a fresh home is seeded without one.

## REQ task-kinds-are-discriminated

Every task SHALL declare exactly one discriminated kind: `builtin`, `agent`,
`subprocess`, or `forge`.
enforced-by: tests/templates/test_models.py::test_task_kind_selects_the_concrete_task_model, tests/templates/test_models.py::test_task_without_a_kind_is_rejected, tests/templates/test_models.py::test_unknown_task_kind_is_rejected

## REQ agent-task-may-select-one-skill

An agent task MAY select one skill as its primary method. A task SHALL NOT
select more than one skill; composable additional guidance SHALL be expressed
through steering profiles.
enforced-by: tests/executor/test_dispatch.py::test_an_agent_task_contract_precedes_its_skill_and_steering
origin: src/kraft/templates/models.py §AgentTask -- the single-skill half is the type (`skill: StrictStr | None`, so a list is a validation error and no runtime check exists to test); the pinned test covers the other half, that composable additional guidance arrives through steering profiles rather than a second skill.

## REQ agent-task-contract-precedes-skill-and-steering

The system SHALL provide an agent task's Kraft-owned output and lifecycle
contract before its selected skill and steering profiles. A selected skill or
steering profile SHALL NOT remove that contract.
enforced-by: tests/executor/test_dispatch.py::test_an_agent_task_contract_precedes_its_skill_and_steering, tests/executor/test_dispatch.py::test_the_seeded_library_steers_from_its_own_profiles_with_no_steering_file

## REQ repository-steering-names-library-profiles

A repository's `steering:` names in `repos.yaml` SHALL name steering profiles
of the template library, the same store a task's `steering:` selects from; no
other steering store SHALL exist. The system SHALL refuse a repository save,
an intake, and a library save that would leave a repository naming a profile
the library does not define, naming the profile and saying where profiles
live. A launch SHALL inject the repository's steering before the task's.
`kraft admin doctor` SHALL fail a row per connected repository whose
`steering:` names a profile the library does not define, naming the repo and
the missing name, reusing the same resolution the refusals above use --
so a repos.yaml hand-edited outside those doors, or a library edited outside
Kraft, does not read healthy until the next intake's refusal.
enforced-by: tests/test_config_repos.py::test_steering_names_are_checked_against_the_library_profiles_given, tests/api/test_repos.py::test_add_repo_with_a_missing_steering_name_is_refused, tests/api/test_repository_steering.py::test_intake_refuses_a_repository_naming_a_profile_the_library_lacks, tests/api/test_repository_steering.py::test_a_library_save_removing_a_profile_a_repository_names_is_refused, tests/adapters/test_agent.py::test_steering_is_repo_first_then_task, frontend/src/ng/shell/aliases.test.tsx::shipped addresses, tests/cli/test_doctor_repos.py::test_doctor_fails_a_repo_naming_a_steering_profile_the_library_lacks, tests/cli/test_doctor_repos.py::test_doctor_passes_a_repo_naming_a_steering_profile_the_library_defines
origin: src/kraft/worker/steering.py -- Kraft-91i6p: 1.0 shipped two steering systems, library profiles frozen at intake and `templates/steering/*.md` files read at each launch; Omid (2026-09-22) kept the library's and removed the files before 1.0. The fold of a leftover `steering/` directory into the library ran until 2.0.

## REQ repository-steering-is-frozen-at-intake

The system SHALL resolve a work item's repository steering at intake and
freeze the text into the item's snapshot with its chain, so that editing a
steering profile or a repository's `steering:` list reaches items filed
afterwards and never one already filed. A snapshot stored before repository
steering was frozen SHALL read its repository's names against the current
library at each launch, and SHALL stop for a human naming a name the library
does not define. A launch against the item's own repository SHALL find its
frozen text by the item's own repo as recorded at intake, not only by
`repos.yaml`'s current `path:` for it, so that a hand-edited path does not
silently drop an in-flight item's frozen steering for that repository; a
repository named nothing at intake still gets nothing, whatever `repos.yaml`
says now, and this SHALL NOT raise merely because some other repository in
the item is steered. A fanned-out member repository's frozen text is still
found only by its own live `repos.yaml` path -- a member's path edited
mid-flight still silently loses its steering (Kraft-ku1um).
enforced-by: tests/api/test_repository_steering.py::test_repository_steering_is_frozen_into_the_snapshot_at_intake, tests/worker/test_steering.py::test_a_frozen_snapshot_answers_whatever_the_live_library_says, tests/api/test_repository_steering.py::test_a_snapshot_from_before_the_freeze_runs_on_the_live_library, tests/worker/test_steering.py::test_a_snapshot_from_before_the_freeze_reads_the_live_library, tests/worker/test_steering.py::test_frozen_steering_survives_the_repos_yaml_path_changing, tests/worker/test_steering.py::test_an_unsteered_repository_in_a_partly_steered_workspace_gets_nothing_and_does_not_raise, tests/executor/test_policy_enforcement_config_errors.py::test_a_gate_review_whose_steering_cannot_be_resolved_ends_undecided_not_raising, tests/executor/test_policy_enforcement_config_errors.py::test_an_escalation_whose_steering_cannot_be_resolved_stops_as_its_own_session[manual]

## REQ a-document-contract-names-the-chain-that-carries-it-on

WHEN an agent task produces a spec or a plan, the system SHALL state in its
Kraft-owned contract, before any selected skill, that the chain implements the
document and that a verification node runs the repository's test suite, whatever
skill the task selects.
enforced-by: tests/skills/test_planning.py::test_a_plan_under_any_method_is_told_verification_runs_the_suite, tests/skills/test_planning.py::test_a_spec_under_any_method_is_told_the_chain_implements_it_headless
origin: src/kraft/adapters/artifact_notes.py -- Kraft-35u4m.3, Kraft-35u4m.4: `spec_author`/`plan_author` may name any plugin's method in `skill:`, and one written for an interactive session plans a full-suite step and waits on a human; the chain context rides in the contract so swapping the method cannot lose it.

## REQ never-signal-steering-reaches-every-launch-path-when-named

Every agent launch -- a chain task, a gate auto-review, an escalation turn --
for a repository that names the `never-signal-processes-you-didnt-start`
library steering profile in its `repos.yaml` `steering:` SHALL carry that
profile's text, on all three of those launch paths. A repository that names
no such profile SHALL carry none of it.
enforced-by: tests/executor/test_dispatch.py::test_no_seeded_agent_task_carries_the_never_signal_rule_by_default, tests/executor/test_dispatch.py::test_an_operator_agent_task_carries_the_rule_only_when_its_repo_names_the_profile[named], tests/executor/test_dispatch.py::test_an_operator_agent_task_carries_the_rule_only_when_its_repo_names_the_profile[unnamed], tests/executor/test_gates.py::test_a_gate_auto_review_launch_carries_the_rule_only_when_the_repo_names_it[named], tests/executor/test_gates.py::test_a_gate_auto_review_launch_carries_the_rule_only_when_the_repo_names_it[unnamed], tests/test_escalate.py::test_an_escalation_launch_carries_the_rule_only_when_the_repo_names_it[named], tests/test_escalate.py::test_an_escalation_launch_carries_the_rule_only_when_the_repo_names_it[unnamed]
origin: src/kraft/adapters/agent.py §SAFETY_RULES (removed, Kraft-c82sp) -- Kraft-5x93b: the legacy registry's `defaults: {agent: {steering: [never-signal-processes-you-didnt-start]}}` gave every agent the rule born of Kraft-f8u3 (a worker SIGKILLed the daemon); V1 first made it contract text appended unconditionally by `build_context`. Omid ruled (2026-09-22) that text is Kraft-dev-specific, so Kraft-c82sp moved it back to an opt-in `library.yaml` steering profile -- the same name the legacy registry named and `steering.migrate_files` still produces from an upgraded install's pre-1.0 seed -- named in `repos.yaml` `steering:` like any other.

## REQ a-turn-left-with-a-running-background-job-fails

IF an agent task's turn ends with a background job still running (a
`local_agent` task, a sub-agent, is not a background job; see subagents.md),
THEN the system SHALL fail the session when it exits, naming each job in the session
log and in a `background_jobs_abandoned` event, and SHALL NOT wait for a
missing result file to say so. A `needs_context` stop SHALL keep its status
and question, with the jobs still named. Every agent launch SHALL be told this
rule, and that the full test suite is the verification node's to run.
enforced-by: tests/adapters/test_background_jobs.py::test_the_claude_reader_names_the_jobs_still_running_when_the_turn_ended[incident], tests/adapters/test_background_jobs.py::test_the_claude_reader_names_the_jobs_still_running_when_the_turn_ended[run-in-background], tests/adapters/test_background_jobs.py::test_the_claude_reader_names_the_jobs_still_running_when_the_turn_ended[waited-on], tests/adapters/test_background_jobs.py::test_the_claude_reader_names_the_jobs_still_running_when_the_turn_ended[subagent-is-not-a-job], tests/adapters/test_background_jobs.py::test_the_claude_reader_names_the_jobs_still_running_when_the_turn_ended[background-agent-call], tests/adapters/test_background_jobs.py::test_the_claude_reader_names_the_jobs_still_running_when_the_turn_ended[task-named-call], tests/adapters/test_background_jobs.py::test_a_turn_left_with_a_running_job_fails_naming_it[claims-done], tests/adapters/test_background_jobs.py::test_a_turn_left_with_a_running_job_fails_naming_it[no-result-file], tests/adapters/test_background_jobs.py::test_a_question_keeps_its_stop_and_still_names_the_job, tests/adapters/test_background_jobs.py::test_a_clean_turn_is_left_alone[nothing-left-running], tests/adapters/test_background_jobs.py::test_a_session_adopted_after_a_restart_is_held_to_the_same_rule, tests/adapters/test_background_jobs.py::test_every_agent_launch_is_told_the_rule_and_where_the_full_suite_runs
origin: src/kraft/adapters/subprocess.py §fail_abandoned_jobs -- Kraft-xvugd, Kraft-nxqft: a worker backgrounded a full-suite run and ended its turn, 68 minutes and $9.46, and the prose rule in agent._CTX had not held

## REQ the-shipped-implementer-runs-under-a-time-cap

The shipped `implementer` task SHALL carry a `time_cap_minutes` default of
120, so a runaway implementation run in either shipped chain stops for a
person.
enforced-by: tests/templates/test_time_caps.py::test_the_shipped_implementer_runs_under_a_default_time_cap[default], tests/templates/test_time_caps.py::test_the_shipped_implementer_runs_under_a_default_time_cap[quick-task]
origin: config/library.yaml §implementer -- Kraft-nxqft; every successful implementer run on record finished inside 96 minutes (p99 73)

## REQ selected-skill-must-be-available

When an agent task selects a skill that its execution environment cannot load,
the task SHALL stop for human action and SHALL NOT substitute a different
method.
enforced-by: tests/executor/test_dispatch.py::test_an_unloadable_selected_skill_stops_for_a_human

## REQ provider-profile-and-agent-task-are-distinct

The system SHALL distinguish a code-owned agent-runtime provider, a configured
harness profile for that provider, and an agent task that selects a profile.
enforced-by: tests/test_harnesses.py::test_harness_profile_selects_only_provider_declared_options, tests/test_harnesses.py::test_harness_profile_provider_must_be_the_harness_it_configures, tests/templates/test_models.py::test_agent_task_selects_a_harness_profile_by_id

## REQ provider-owns-runtime-mechanics

An agent-runtime provider SHALL own invocation, context delivery, supported
runtime options, session resumption, skill loading, and normalized task
results for its runtime.
enforced-by: tests/executor/test_dispatch.py::test_each_task_kind_reaches_its_own_adapter, tests/executor/test_dispatch.py::test_an_agent_task_contract_precedes_its_skill_and_steering, tests/executor/test_dispatch.py::test_a_typed_agent_task_reports_the_providers_own_normalized_result, tests/adapters/test_agent.py::test_a_typed_agent_task_resolves_through_provider_declared_options
origin: src/kraft/harness.py §build_argv -- five of the six mechanics are pinned above (invocation, context delivery, runtime options, skill loading, normalized results), each through a typed dispatch. **Session resumption is not**, and cannot be yet: a V1 `AgentTask` has no field that asks for a resumed provider session, so no chain dispatch reaches `build_argv`'s `resume` path. Its only caller is `kraft.escalate.dispatch`, whose launch is an ordinary typed `AgentTask` (`escalate.ESCALATION_TASK`) but which resumes its thread by its own session id rather than through any task field; the provider-side spelling meanwhile is covered by tests/adapters/test_agent.py::test_the_provider_spells_session_resumption_for_an_agent_task, which is harness-level and deliberately not claimed as this requirement's evidence.

## REQ provider-declares-harness-capabilities

An agent-runtime provider SHALL declare the capabilities and runtime-option
schema it supports. Harness profiles and templates SHALL only select from that
provider-declared surface.
enforced-by: tests/test_harnesses.py::test_harness_profile_rejects_an_option_the_provider_does_not_declare, tests/test_harnesses.py::test_harness_profile_rejects_a_value_the_provider_rejects, tests/templates/test_environment.py::test_a_profile_default_the_provider_does_not_declare_is_refused
origin: src/kraft/templates/environment.py -- `HarnessProfileTable.from_yaml` is the file boundary, so the check now fires when `harnesses.yaml` is read rather than only when a profile is constructed in code.

## REQ harness-profile-has-safe-instance-configuration

A harness profile MAY configure an enabled runtime instance, executable or
connection choice, and default runtime options. It SHALL NOT require template
authors to configure provider command syntax or result parsing.
enforced-by: tests/test_harnesses.py::test_harness_profile_selects_only_provider_declared_options, tests/test_harnesses.py::test_harness_profile_reports_unavailable_when_disabled, tests/templates/test_environment.py::test_harness_profiles_load_against_their_provider_declarations, tests/templates/test_environment.py::test_a_profile_whose_provider_is_not_its_harness_id_is_refused, tests/templates/test_environment.py::test_the_seeded_harnesses_yaml_loads_and_covers_the_seeded_library, tests/executor/test_dispatch.py::test_the_seeded_library_dispatches_through_its_real_harness_profiles[spec], tests/executor/test_dispatch.py::test_the_seeded_library_dispatches_through_its_real_harness_profiles[plan]
origin: src/kraft/templates/environment.py -- a profile names a provider and its defaults; it carries no command syntax or result parsing, and an unknown provider is refused at load rather than becoming an arbitrary command fragment. Reached at runtime through `adapters/agent.py` §harness_profile, which every V1 agent launch (`resolve_agent_task`: chain dispatch and gate auto-review) resolves a task's `harness:` through; the dispatch test drives the seeded library's own `claude` profile against `spec` and `plan`, with its `executable:` pointed at a fake.

## REQ agent-task-selects-capability-compatible-runtime-options

An agent task MAY select a harness profile and override its runtime defaults
only with options supported by the selected provider and allowed by policy.
enforced-by: tests/test_harnesses.py::test_harness_profile_selects_only_provider_declared_options, tests/test_harnesses.py::test_harness_profile_rejects_a_value_the_provider_rejects, tests/adapters/test_agent.py::test_a_task_overrides_its_harness_profiles_defaults, tests/templates/test_policy_scopes.py::test_materialization_refuses_an_agent_task_on_a_harness_its_policy_disallows[task-scope], tests/executor/test_policy_enforcement.py::test_a_harness_its_policy_disallows_never_launches

## REQ agent-profile-is-a-provider-keyed-model-tier

`harnesses.yaml` MAY declare `profiles:`, named model tiers. Each SHALL name a
model per provider id (at least one, every key an installed provider) and MAY
name one effort, which at least one of its providers SHALL accept. A profile
MAY omit any provider. A file with no `profiles:` SHALL load as before, with no
agent profiles. The shipped `harnesses.yaml` SHALL declare `deep`, `strong` and
`fast`.
enforced-by: tests/test_agent_profiles.py::test_the_shipped_harnesses_file_ships_deep_strong_and_fast, tests/test_agent_profiles.py::test_an_absent_profiles_section_is_an_empty_table, tests/test_agent_profiles.py::test_a_bad_profile_definition_is_refused_at_load[unknown-provider], tests/test_agent_profiles.py::test_a_bad_profile_definition_is_refused_at_load[empty-model], tests/test_agent_profiles.py::test_a_bad_profile_definition_is_refused_at_load[no-model], tests/test_agent_profiles.py::test_a_bad_profile_definition_is_refused_at_load[bad-effort], tests/test_agent_profiles.py::test_a_bad_profile_definition_is_refused_at_load[extra-key], tests/test_agent_profiles.py::test_a_profile_id_must_be_an_identifier, tests/test_agent_profiles.py::test_one_named_provider_accepting_the_effort_is_enough
origin: src/kraft/templates/environment.py §AgentProfile -- Kraft-ps1ao. Keyed by provider, not harness id, so two harnesses on one provider share one spelling; parsed by `HarnessProfileTable.from_mapping` beside the harness profiles.

## REQ agent-task-selects-one-model-route

An agent task SHALL take its model from exactly one route: `profile:`, or its
own `model:`/`effort:`. A resolved task setting both SHALL be refused naming
the task. Through `extends`, and through a retry's or revision's task
override, the nearer layer's route SHALL win whole: a `profile:` drops the
inherited `model`/`effort`, and a `model:` or `effort:` drops the inherited
`profile`.
enforced-by: tests/test_agent_profiles.py::test_a_task_selecting_a_profile_and_a_model_is_refused, tests/test_agent_profiles.py::test_a_library_task_selecting_both_routes_is_refused_naming_it, tests/test_agent_profiles.py::test_the_nearer_layers_route_wins_whole_through_extends[profile-over-fields], tests/test_agent_profiles.py::test_the_nearer_layers_route_wins_whole_through_extends[model-over-profile], tests/test_agent_profiles.py::test_the_nearer_layers_route_wins_whole_through_extends[effort-over-profile], tests/test_agent_profiles.py::test_the_nearer_layers_route_wins_whole_through_extends[fields-merge], tests/test_agent_profiles.py::test_a_retry_override_of_the_model_displaces_the_profile
origin: src/kraft/templates/models.py §displaced_route -- Kraft-ps1ao. Applied in `templates/library.py` §_merge_chain for the tasks namespace and in `templates/retry.py` §validate_retry_override, so the XOR check on `AgentTask` never trips on inheritance.

## REQ agent-profile-fills-the-tasks-own-rung

A task's agent profile SHALL supply the model for its harness's provider and
the profile's effort at the rung the task's own `model:`/`effort:` occupy: the
node override, the item override and escalation SHALL still beat it, and it
SHALL beat the repository's `models:` and the harness's `defaults:`. The
profile's name SHALL be frozen with the chain; the body of a local profile
SHALL be read from `harnesses.yaml` at every launch, and an add-on profile's
body from the add-on version the item pinned.
enforced-by: tests/test_agent_profiles.py::test_a_profile_fills_the_tasks_own_rung, tests/test_agent_profiles.py::test_the_profile_body_is_read_live_and_its_name_is_frozen, tests/addons/test_pins.py::test_a_launch_reads_the_version_the_item_started_with
origin: src/kraft/adapters/agent.py §resolve_agent_task -- Kraft-ps1ao. `resolve_invocation` is unchanged; the profile's values enter the binding where `task.model`/`task.effort` did.

## REQ agent-profile-pairing-is-checked-and-never-substituted

A task whose profile is missing, names no model for its harness's provider, or
names a model or effort that provider refuses SHALL be reported naming the
chain, task, profile, provider and harness: on the Settings view of
`harnesses.yaml`, as a failing `kraft admin doctor` check, and by refusing a
harness save that would cause it. At launch such a task SHALL stop for a human
(`ProfileUnavailable`) and SHALL NOT run a substituted model. A profile that
omits a provider no task pairs it with SHALL be no problem. The harness and
profile names the built-in `kraft-default` requires are the one exception to
"never substituted": when a home lacks them they come from Kraft's package, and
the Settings view labels them as from the package.
enforced-by: tests/addons/test_builtin.py::test_the_builtins_profiles_fall_back_to_the_package[no-profiles-section], tests/test_agent_profiles.py::test_a_profile_omitting_a_provider_nobody_pairs_is_no_problem, tests/test_agent_profiles.py::test_only_the_task_pairing_a_missing_provider_is_refused, tests/test_agent_profiles.py::test_doctor_fails_a_pairing_the_launch_would_refuse[missing], tests/test_agent_profiles.py::test_doctor_fails_a_pairing_the_launch_would_refuse[no-provider], tests/test_agent_profiles.py::test_doctor_fails_a_pairing_the_launch_would_refuse[effort], tests/test_agent_profiles.py::test_doctor_fails_a_pairing_the_launch_would_refuse[model], tests/test_agent_profiles.py::test_doctor_is_quiet_about_a_clean_pairing, tests/test_agent_profiles.py::test_a_harness_save_that_breaks_a_pairing_is_refused, tests/test_agent_profiles.py::test_a_profile_missing_at_launch_stops_the_task_for_a_human, tests/test_agent_profiles.py::test_the_shipped_library_on_an_rc_harnesses_file_uses_the_packaged_profiles
origin: src/kraft/templates/environment.py §pairing_problem -- Kraft-ps1ao. The one reason text; `api/routes/harnesses.py` §_problems, `doctor.py` §_pairing_checks and `adapters/profiles.py` §resolve_profile all call it.

## REQ agent-profiles-are-listed-read-only

`GET /harnesses/profiles`, `kraft admin harnesses` and Settings → Harnesses
SHALL list each agent profile with its effort, its model per provider, the
library tasks that select it (as `extends` resolves them) and any pairing
problem. Profiles SHALL be edited in the file only; a profile filled in from
Kraft's package because the file lacks it SHALL be labelled as such and refused
for edits.
enforced-by: tests/test_agent_profiles.py::test_a_profile_omitting_a_provider_nobody_pairs_is_no_problem, tests/test_agent_profiles.py::test_a_task_overriding_its_parents_profile_does_not_use_it, tests/cli/test_admin_harnesses.py::test_the_agent_profiles_follow_with_their_model_per_provider, frontend/src/ng/harnesses/problems.test.tsx::problems, tests/drafts/test_harnesses_builtin.py::test_settings_labels_packaged_profiles
origin: src/kraft/api/routes/harnesses.py §_agent_profiles_view -- Kraft-ps1ao. Settings → Harnesses renders it in `HarnessesPage`'s agent profiles panel.

## REQ shipped-library-selects-profiles-and-upgrades-unchanged

The shipped library's `implementer`, `repair_verification`,
`repair_mr_feedback`, `repair_mr_checks` and `strict_judge` SHALL select
`profile: strong`, and every shipped agent task SHALL launch with the same
harness, model and effort as before profiles existed. An install seeded
before then SHALL keep its `library.yaml` and `harnesses.yaml` (nothing is
migrated) and SHALL launch every task as before; a fresh seed SHALL get
the profiles with thin chains that extend the built-in `kraft-default`, which
carries the library; the package SHALL supply the profiles an older home lacks.
enforced-by: tests/test_agent_profiles.py::test_the_shipped_library_selects_profiles_and_launches_as_before, tests/test_agent_profiles.py::test_an_rc_home_keeps_its_files_and_launches_as_before, tests/test_agent_profiles.py::test_a_fresh_seed_gets_the_library_and_its_profiles_together, tests/test_agent_profiles.py::test_the_shipped_library_on_an_rc_harnesses_file_uses_the_packaged_profiles
origin: config/library.yaml -- Kraft-ps1ao. `config/harnesses.yaml` ships the tiers; `addons/builtin.py` §write_thin_seed seeds the thin chains over the built-in.

## REQ node-override-extra-prompt-is-appended

A work item's per-node override MAY carry an `extra_prompt`. The system SHALL
append it to the instruction of every agent task that node dispatches (its
steps, `on_failure`, `fix_loop`, judge and stuck escalation), after the task's
own prompt, and SHALL NOT replace that prompt or reach another node's tasks, a
gate's `auto_review`, or the item-scoped interactive escalation turn. Like the
rest of the node override, it SHALL be refused once the node has started.
enforced-by: tests/executor/test_node_extra_prompt.py::test_extra_prompt_reaches_every_agent_task_of_its_node_only, tests/test_overrides.py::test_node_override_takes_an_extra_prompt_string_and_nothing_else, tests/test_item_overrides.py::test_patch_sets_a_node_extra_prompt_and_409s_once_the_node_started, tests/cli/test_verbs.py::test_a_node_gets_its_model_effort_and_extra_prompt_from_the_terminal, tests/test_mcp.py::test_set_node_overrides_forwards_model_effort_and_extra_prompt
origin: src/kraft/overrides.py §extra_prompt_note -- Kraft-a7ers. Appended in `executor/dispatch.py` §_dispatch_task after the instruction is built, so a fix loop's or recovery's own instruction gets it too; a gate's `auto_review` is dispatched by `gate_review` and takes item-wide overrides only. Stored on the item (`work_items.node_overrides`), not a chain edit, so the frozen chain is untouched.

## REQ node-override-model-effort-checked-against-its-harness

The system SHALL refuse a per-node override's `model`, `escalate_model` or
`effort` when it is set (at intake or on a patch) if the harness of any of that
node's agent tasks does not declare the capability or does not accept the
value, naming the harness and the task. It SHALL NOT defer that refusal to the
launch.
enforced-by: tests/test_item_overrides.py::test_a_node_override_the_node_harness_refuses_is_refused_at_both_doors[effort], tests/test_item_overrides.py::test_a_node_override_the_node_harness_refuses_is_refused_at_both_doors[model], tests/test_item_overrides.py::test_a_node_override_the_node_harness_refuses_is_refused_at_both_doors[escalate_model], tests/test_item_overrides.py::test_a_node_override_the_node_harness_refuses_is_refused_at_both_doors[accepted]
origin: src/kraft/overrides.py §harness_refusal -- Kraft-a7ers. Called from `api/routes/work_items.py` §_check_node_overrides, which both intake and PATCH go through. Each task's profile is resolved to its provider (`adapters/agent.py` §harness_profile) and held to `Harness.supports`/`value_ok`; a profile that cannot be resolved is left to the launch, which stops on it already.

## REQ item-override-model-effort-checked-against-every-nodes-harness

The system SHALL refuse a work item's own (item-wide) `agent_overrides`'
`model`, `escalate_model` or `effort` on a `PATCH` if the harness of any agent
task across the item's whole materialized chain does not declare the
capability or does not accept the value, naming the node and the harness. It
SHALL NOT defer that refusal to the launch, and it SHALL reuse the per-node
override's own check rather than a second one.
enforced-by: tests/test_item_overrides_agent.py::test_an_item_wide_agent_override_the_chain_harness_refuses_is_refused[effort], tests/test_item_overrides_agent.py::test_an_item_wide_agent_override_the_chain_harness_refuses_is_refused[model], tests/test_item_overrides_agent.py::test_an_item_wide_agent_override_the_chain_harness_refuses_is_refused[escalate_model], tests/test_item_overrides_agent.py::test_an_item_wide_agent_override_the_chain_harness_refuses_is_refused[accepted]
origin: src/kraft/overrides.py §item_harness_refusal -- Kraft-1qlgc. Wraps §harness_refusal (one function, two callers) over every node of the materialized chain instead of one. Called from `api/routes/work_items.py`'s `PATCH /work-items/{wid}`, the one door that persists item-wide `agent_overrides` -- CLI `set-overrides` and MCP `set_agent_overrides` both call it. Intake (`POST /work-items`) has no `agent_overrides` field to check; an item-wide override is set only after filing.

## REQ node-override-beats-item-override-beats-the-task

An agent task's model, escalate model and effort SHALL come from its node's
per-item override when one is set. Otherwise they SHALL come from the work
item's own item-wide override, and only then from the task's own route (its
agent profile, or its own `model:`/`effort:`) and the defaults beneath it.
enforced-by: tests/executor/test_dispatch.py::test_node_override_beats_item_override_beats_the_task[model], tests/executor/test_dispatch.py::test_node_override_beats_item_override_beats_the_task[effort], tests/executor/test_dispatch.py::test_node_override_beats_item_override_beats_the_task[escalate_model]
origin: src/kraft/executor/dispatch.py §_dispatch_task -- the node override's model/effort keys are merged over the item's `agent_overrides` and handed to `adapters/agent.py` §resolve_agent_task as the one item override, which beats the task's binding, the repository's `models:` and the profile's `defaults:` (Kraft-df4tc, Kraft-a7ers).

## REQ unavailable-selected-harness-needs-human

When a selected harness profile is unavailable at runtime and the task declares
no fallback list, the task SHALL stop for human action and SHALL NOT select a
different harness.
enforced-by: tests/executor/test_dispatch.py::test_an_unavailable_selected_harness_stops_for_a_human[absent], tests/executor/test_dispatch.py::test_an_unavailable_selected_harness_stops_for_a_human[disabled], tests/executor/test_dispatch.py::test_an_unavailable_selected_harness_stops_for_a_human[unknown-provider], tests/executor/test_dispatch.py::test_an_unavailable_selected_harness_stops_for_a_human[no-file], tests/executor/test_dispatch.py::test_an_unavailable_selected_harness_stops_for_a_human[unapplied-default], tests/skills/test_gate_review.py::test_a_reviewer_on_an_unavailable_profile_launches_nothing_and_claims_nothing

## REQ rate-limited-launch-falls-back-to-next-candidate

When an agent task with a fallback list is rate-limited and a later candidate
remains, the system SHALL relaunch the task on the next available candidate in
the same dispatch, as a new session with the task's original instruction, the
node's `extra_prompt`, and a note that an earlier rate-limited attempt may have
left partial work. A fallback list SHALL be the task's own when it sets one, else its agent
profile's, and an entry's profile's own list SHALL NOT be followed. A fallback
entry SHALL keep from the task's own launch what it omits, its route replacing
a profile route whole, and SHALL NOT carry the work item's or the node's model and effort
overrides, nor an escalation model. A switch SHALL spend no `rate_limit_retries`
and SHALL pass the same pre-launch budget check as any launch. When no
candidate remains, the task SHALL park as rate-limited until the earliest reset
among the candidates found limited.
enforced-by: tests/executor/test_launch_fallback.py::test_a_rate_limited_launch_falls_back_in_the_same_dispatch, tests/executor/test_launch_fallback.py::test_the_fallback_is_told_about_the_limited_attempt_only_after_one_ran, tests/executor/test_launch_fallback.py::test_a_switch_bumps_no_rate_limit_counter, tests/executor/test_launch_fallback.py::test_all_candidates_limited_parks_until_the_earliest_reset, tests/executor/test_launch_fallback.py::test_a_fallback_launch_is_refused_by_the_budget, tests/executor/test_launch_fallback.py::test_overrides_apply_to_the_primary_only_and_extra_prompt_is_carried[item-override], tests/executor/test_launch_fallback.py::test_overrides_apply_to_the_primary_only_and_extra_prompt_is_carried[escalation], tests/templates/test_fallback_entries.py::test_an_entry_keeps_what_it_omits_from_the_task[harness], tests/templates/test_fallback_entries.py::test_an_entry_keeps_what_it_omits_from_the_task[model], tests/templates/test_fallback_entries.py::test_an_entry_keeps_what_it_omits_from_the_task[effort], tests/templates/test_fallback_entries.py::test_an_entry_keeps_what_it_omits_from_the_task[harness-and-model], tests/executor/test_launch_fallback_profiles.py::test_a_profiles_own_list_moves_a_limited_launch_to_another_tier, tests/executor/test_launch_fallback_profiles.py::test_a_model_entry_replaces_a_profile_route_whole, tests/templates/test_fallback_entries.py::test_each_entry_shape_against_both_primary_routes[harness], tests/templates/test_fallback_entries.py::test_each_entry_shape_against_both_primary_routes[profile], tests/templates/test_fallback_entries.py::test_each_entry_shape_against_both_primary_routes[model], tests/templates/test_fallback_entries.py::test_a_profile_task_takes_its_profiles_list_and_lists_do_not_chain, tests/templates/test_fallback_entries.py::test_a_tasks_own_list_replaces_its_profiles[replaces]
origin: src/kraft/executor/dispatch.py §dispatch_node -- the candidate loop over `executor/fallback.py` §candidates, Kraft-0a3h8; the park reads `launch_fallback_exhausted` in `executor/stops.py` §latest_rate_limit.

## REQ known-limited-candidate-is-skipped-until-reset

A launch of a task with a fallback list SHALL skip a candidate whose harness
and resolved model were rate-limited, on any work item, with a reset still
ahead, and SHALL use it again once that reset has passed. A rate-limit event
recorded without a harness SHALL never match.
enforced-by: tests/executor/test_launch_fallback.py::test_a_limit_hit_on_one_item_is_skipped_by_another_until_reset, tests/executor/test_launch_fallback.py::test_a_hit_that_does_not_match_is_not_remembered[pre-change-event], tests/executor/test_launch_fallback.py::test_a_hit_that_does_not_match_is_not_remembered[reset-passed], tests/executor/test_launch_fallback.py::test_a_hit_that_does_not_match_is_not_remembered[other-harness], tests/executor/test_launch_fallback.py::test_a_hit_that_does_not_match_is_not_remembered[other-model], tests/executor/test_launch_fallback.py::test_the_relaunch_starts_from_the_top_once_the_first_choice_is_back, tests/executor/test_launch_fallback.py::test_the_known_limited_lookup_uses_the_events_type_index
origin: src/kraft/executor/fallback.py §known_limited -- the newest `rate_limit_hit` for the harness id and model (written by `adapters/subprocess.py` §run_task), looked up through `idx_events_type` (`db.py` migration 37).

## REQ fallback-is-opt-in

An agent task with no fallback list (none of its own and none on its agent
profile), or an empty one of its own, SHALL launch, park on a
rate limit and stop on an unavailable harness exactly as it would without the
feature, and SHALL NOT consult rate-limit memory. No shipped task or agent
profile declares a fallback list.
enforced-by: tests/executor/test_launch_fallback.py::test_a_task_without_a_list_never_consults_memory, tests/executor/test_launch_fallback.py::test_a_task_without_a_list_parks_on_a_limit_as_before, tests/templates/test_fallback_entries.py::test_no_list_is_the_task_alone[unset], tests/templates/test_fallback_entries.py::test_no_list_is_the_task_alone[empty], tests/executor/test_launch_fallback_profiles.py::test_a_tasks_empty_list_overrides_its_profiles, tests/templates/test_fallback_entries.py::test_a_tasks_own_list_replaces_its_profiles[disables]
origin: src/kraft/executor/dispatch.py §dispatch_node -- `listed` gates every fallback behaviour (Kraft-0a3h8).

## REQ unavailable-candidate-falls-back-to-next

For an agent task with a fallback list, a candidate whose harness is absent,
disabled or carries a default Kraft cannot apply, whose agent profile is
missing or names no model for its provider, or whose executable is not
on `PATH` outside a sandbox, SHALL be skipped for the next candidate, rechecked
at every launch. When every candidate is unavailable and none was rate-limited,
the task SHALL stop for human action with a reason naming each candidate and
why. A disabled fallback harness SHALL NOT count as a pairing problem.
enforced-by: tests/executor/test_launch_fallback.py::test_an_unavailable_candidate_falls_back_to_the_next[absent], tests/executor/test_launch_fallback.py::test_an_unavailable_candidate_falls_back_to_the_next[disabled], tests/executor/test_launch_fallback.py::test_an_unavailable_candidate_falls_back_to_the_next[unapplied-default], tests/executor/test_launch_fallback.py::test_an_unavailable_candidate_falls_back_to_the_next[not-on-path], tests/executor/test_launch_fallback.py::test_every_candidate_unavailable_stops_for_a_human_naming_each, tests/executor/test_launch_fallback.py::test_a_profile_on_an_unknown_provider_leaves_no_candidate, tests/executor/test_launch_fallback.py::test_an_unavailable_skip_adds_no_rate_limit_note, tests/api/test_harnesses.py::test_disabling_a_fallback_harness_is_not_a_pairing_problem, tests/executor/test_launch_fallback_profiles.py::test_an_entry_profile_with_no_model_for_the_provider_is_skipped, tests/executor/test_launch_fallback.py::test_a_sandboxed_launch_skips_the_host_path_check
origin: src/kraft/executor/dispatch.py §dispatch_node -- `HarnessUnavailable` and `executor/fallback.py` §require_on_path skip a candidate when the task has a list (Kraft-0a3h8).

## REQ fallback-never-escapes-allowed-harnesses

Materialization SHALL refuse an agent task any of whose own fallback entries
names a harness outside the task's `allowed_harnesses`, and a launch SHALL
skip, as unavailable, an entry of its agent profile's list that does.
enforced-by: tests/templates/test_fallback_entries.py::test_a_fallback_harness_outside_allowed_harnesses_fails_materialization, tests/executor/test_launch_fallback_profiles.py::test_a_profile_list_entry_outside_allowed_harnesses_never_runs
origin: src/kraft/templates/models.py §MaterializedChain -- next to the task's own `allowed_harnesses` check (Kraft-0a3h8).

## REQ fallback-entry-is-validated

A fallback entry SHALL be refused at load when it names none of harness,
profile, model and effort, selects a profile and a model or effort together,
or carries an unknown key, and an agent profile's list SHALL be refused when an
entry names a profile that is not defined; a gate's review task SHALL NOT declare its own
fallback list. A harness save SHALL be refused, and `kraft admin doctor` SHALL fail, when a
fallback entry of a chain's task (from its own list or its profile's) cannot
pair with its harness, naming the task, the list's source and the entry's
index; Settings → Harnesses SHALL show a profile's list with each entry's
problems.
enforced-by: tests/templates/test_fallback_entries.py::test_a_malformed_entry_is_refused_at_load[empty], tests/templates/test_fallback_entries.py::test_a_malformed_entry_is_refused_at_load[unknown-key], tests/templates/test_fallback_entries.py::test_a_malformed_entry_is_refused_at_load[not-a-string], tests/templates/test_fallback_entries.py::test_an_empty_entry_says_why, tests/templates/test_fallback_entries.py::test_a_gate_review_task_refuses_a_fallback_list, tests/api/test_harnesses.py::test_a_save_a_fallback_entry_cannot_pair_with_is_refused_naming_the_entry, tests/templates/test_fallback_entries.py::test_an_entry_with_a_profile_and_a_model_is_refused, tests/templates/test_fallback_entries.py::test_a_bad_profile_list_is_refused_when_harnesses_yaml_loads[unknown-profile], tests/templates/test_fallback_entries.py::test_a_bad_profile_list_is_refused_when_harnesses_yaml_loads[both-routes], tests/templates/test_fallback_entries.py::test_a_bad_profile_list_is_refused_when_harnesses_yaml_loads[unknown-key], tests/templates/test_fallback_entries.py::test_a_bad_profile_list_is_refused_when_harnesses_yaml_loads[empty], tests/test_fallback_profiles.py::test_a_profiles_list_is_shown_with_each_entrys_problems, tests/test_fallback_profiles.py::test_a_save_that_breaks_a_profile_entrys_pairing_is_refused, tests/test_fallback_profiles.py::test_doctor_fails_a_fallback_entry_the_launch_would_refuse[profile-list], tests/test_fallback_profiles.py::test_doctor_fails_a_fallback_entry_the_launch_would_refuse[task-list], tests/test_fallback_profiles.py::test_doctor_is_quiet_when_every_entry_pairs
origin: src/kraft/templates/models.py §FallbackEntry, and `api/routes/harnesses.py` §_problems for the pairing (Kraft-0a3h8).

## REQ every-fallback-switch-is-logged

Every skip or switch between candidates SHALL write exactly one
`launch_fallback` event naming the task, what it moved from and to, the reason
(`rate_limit_hit`, `known_limited` or `unavailable`), the reset when known and
whether an override was not carried, and one server log line. The item timeline
SHALL render it as one sentence, and the board card of an item whose latest
launch ran on a fallback SHALL carry a marker with that sentence.
enforced-by: tests/executor/test_launch_fallback.py::test_a_rate_limited_launch_falls_back_in_the_same_dispatch, tests/executor/test_launch_fallback.py::test_all_candidates_limited_parks_until_the_earliest_reset, tests/executor/test_launch_fallback.py::test_every_candidate_unavailable_stops_for_a_human_naming_each, tests/api/test_board.py::test_a_card_marks_an_item_whose_last_launch_ran_on_a_fallback, frontend/src/ng/board/rowText.test.ts::adds the fallback harness a run is on (GAP §2 #24)
origin: src/kraft/executor/fallback.py §Attempts -- one event per candidate left behind, written once the next is known; `api/routes/board.py` §_ran_on_fallback for the card (Kraft-0a3h8).

## REQ agent-roles-use-ordinary-agent-task-runtime-configuration

Ordinary work, recovery, fixing, judging, and escalation agent roles SHALL use
ordinary agent-task harness and runtime configuration. The system SHALL NOT
require special runtime fields for escalation or judging.
enforced-by: tests/test_escalate.py::test_dispatch_resolves_its_agent_through_its_harness_profile, tests/test_escalate.py::test_an_escalation_on_an_unavailable_profile_launches_nothing, tests/executor/test_stuck_escalation.py::test_escalation_runs_only_after_recovery_and_the_fix_loop_and_retries_the_node, tests/executor/test_seeded_failure_walk.py::test_the_judge_launches_on_its_own_runtime_not_the_fixers

## REQ judge-runtime-is-independent-from-fixer-runtime

A judge's selected harness and runtime options SHALL be independent from the
fixing tasks it assesses.
enforced-by: tests/executor/test_seeded_failure_walk.py::test_the_judge_launches_on_its_own_runtime_not_the_fixers

## REQ review-package-is-delivered-to-a-task-that-declares-it

An agent task that declares the `review_package` input SHALL be handed the
change under review -- the whole branch on its first session, then only what
changed since its previous session -- and a task that does not declare it
SHALL NOT be.
enforced-by: tests/executor/test_agent_inputs.py::test_the_review_package_reaches_only_a_task_that_declares_it[declared], tests/executor/test_agent_inputs.py::test_the_review_package_reaches_only_a_task_that_declares_it[undeclared], tests/executor/test_agent_inputs.py::test_the_seeded_code_review_reads_the_review_package_through_its_method, tests/executor/test_seeded_failure_walk.py::test_a_failing_review_walks_verifications_own_fix_loop_never_the_implementer
origin: src/kraft/templates/models.py §AgentInput -- declared on the task (`inputs: [review_package]`), not keyed on a task's name. Delivered by `executor/dispatch.py` §dispatch_node through `prompts.review_package` and `adapters/agent.py`'s `$KRAFT_REVIEW_PACKAGE`; the seeded fix-loop judge is its first consumer, and the default chain's in-loop code review (`verification.review.code_review`) its second.

## REQ bot-feedback-is-delivered-to-a-task-that-declares-it

An agent task that declares the `bot_feedback` input SHALL be handed what the
review bots said, as the review wait collected it for this pass of the node,
and a task that does not declare it SHALL NOT be. In a reply round it SHALL be handed
the collection the round's review wait made, not the earlier measurement's.
enforced-by: tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[declared], tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[undeclared], tests/executor/test_agent_inputs.py::test_the_collection_read_is_this_nodes_this_rounds_and_this_runs[this-round], tests/executor/test_agent_inputs.py::test_the_collection_read_is_this_nodes_this_rounds_and_this_runs[stale-round-collection-ignored], tests/executor/test_agent_inputs.py::test_the_collection_read_is_this_nodes_this_rounds_and_this_runs[left-before-a-restart], tests/store/test_sessions_reuse.py::test_a_reply_round_barrier_excludes_earlier_sessions[before-the-event-excluded]
origin: src/kraft/templates/models.py §AgentInput -- declared as `inputs: [bot_feedback]` and delivered by `executor/dispatch.py` §dispatch_node through `prompts.bot_feedback` and `adapters/agent.py`'s `$KRAFT_BOT_FEEDBACK`; the collection is written by the node's `mr.automated_review` wait (`adapters/forge/run.py` §_collect_review).

## REQ bot-feedback-with-nothing-to-judge-starts-no-agent

WHEN the review wait's collection for this pass of the node holds no unresolved
bot thread, no review check that did not pass (an unfinished one included) and
no bot summary or review with a non-blank body (an approval's included), the
system SHALL record a task that declares `bot_feedback` as done with no findings
and SHALL NOT start an agent for it. In a reply round the agent SHALL start only for a
note a configured bot added after the latest triage read the bots, in a thread the
round was started for.
enforced-by: tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[empty-collection-skips], tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[bodyless-approval-skips], tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[blank-body-approval-skips], tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[approval-with-a-body-runs], tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[failed-check-runs], tests/executor/test_agent_inputs.py::test_bot_feedback_is_delivered_only_when_declared[unfinished-check-runs], tests/executor/test_agent_inputs.py::test_a_skipped_triage_is_not_the_previous_review_of_the_next_round, tests/executor/test_agent_inputs.py::test_bot_feedback_in_a_reply_round[new-bot-note-runs], tests/executor/test_agent_inputs.py::test_bot_feedback_in_a_reply_round[answer-before-the-last-read-skips], tests/executor/test_agent_inputs.py::test_bot_feedback_in_a_reply_round[a-person-note-skips]
origin: src/kraft/executor/round_prompts.py §bot_feedback_source -- triage only when the bots said something that could need a change; GitHub keeps an approval's body (adapters/forge/gh.py §_bot_feedback), GitLab's approval writes no summary.

## REQ triage-verdict-is-delivered-to-the-review-brief

An agent task that declares the `triage_verdict` input SHALL be pointed at the
latest verdict of the chain's review-bot triage, by path, and SHALL NOT be when
no triage has judged anything: a triage skipped for having nothing to read is no
verdict. When Kraft replied on the merge request, it SHALL also be pointed at the
reply report beside the verdict.
enforced-by: tests/executor/test_round_prompts.py::test_the_brief_is_told_where_the_triage_verdict_is[a-reply-report-beside-the-verdict], tests/executor/test_round_prompts.py::test_the_brief_is_told_where_the_triage_verdict_is[a-triage-ran], tests/executor/test_round_prompts.py::test_the_brief_is_told_where_the_triage_verdict_is[only-a-skip-row], tests/executor/test_round_prompts.py::test_the_brief_is_told_where_the_triage_verdict_is[a-skip-after-a-verdict], tests/executor/test_round_prompts.py::test_the_brief_is_told_where_the_triage_verdict_is[chain-without-triage], tests/executor/test_agent_inputs.py::test_the_triage_verdict_reaches_only_a_task_that_declares_it[declared], tests/executor/test_agent_inputs.py::test_the_triage_verdict_reaches_only_a_task_that_declares_it[undeclared], tests/skills/test_review_feedback.py::test_the_review_brief_is_told_to_report_what_the_triage_declined
origin: src/kraft/templates/models.py §AgentInput -- declared as `inputs: [triage_verdict]` on the seeded `write_summary` and delivered by `executor/dispatch.py` §dispatch_node through `prompts.triage_verdict_note`, the verdict being the triage session `prompts.last_review_session` returns.

## REQ pr-rules-are-pointed-at-by-path

An agent task that declares the `pr_rules` input SHALL be told, by path, where
the repository keeps its own rules for driving a pull request: the first of
`.claude/skills/steward/SKILL.md`, `.agents/skills/steward/SKILL.md`,
`.claude/skills/babysit/SKILL.md` and `.agents/skills/babysit/SKILL.md`
committed on the item's branch, on its own pass and a fix loop's alike. A file
that is not committed SHALL NOT count, the file's text SHALL NOT reach the
prompt, and a task that does not declare the input SHALL NOT be told.
enforced-by: tests/executor/test_agent_inputs.py::test_pr_rules_reach_only_a_task_that_declares_them[declared], tests/executor/test_agent_inputs.py::test_pr_rules_reach_only_a_task_that_declares_them[fix-loop-override], tests/executor/test_agent_inputs.py::test_pr_rules_reach_only_a_task_that_declares_them[undeclared], tests/executor/test_prompts.py::test_the_first_committed_pr_rules_file_is_pointed_at[claude-steward-first], tests/executor/test_prompts.py::test_the_first_committed_pr_rules_file_is_pointed_at[steward-before-babysit], tests/executor/test_prompts.py::test_the_first_committed_pr_rules_file_is_pointed_at[claude-before-agents], tests/executor/test_prompts.py::test_the_first_committed_pr_rules_file_is_pointed_at[agents-babysit-last], tests/executor/test_prompts.py::test_the_first_committed_pr_rules_file_is_pointed_at[none], tests/executor/test_prompts.py::test_the_first_committed_pr_rules_file_is_pointed_at[uncommitted-ignored], tests/executor/test_prompts.py::test_an_unreadable_tree_points_at_no_pr_rules, tests/executor/test_agent_inputs.py::test_the_seeded_merge_request_tasks_declare_pr_rules[repair_mr_feedback], tests/executor/test_agent_inputs.py::test_the_seeded_merge_request_tasks_declare_pr_rules[triage_review_feedback], tests/executor/test_agent_inputs.py::test_the_seeded_merge_request_tasks_declare_pr_rules[repair_mr_checks], tests/executor/test_agent_inputs.py::test_the_seeded_merge_request_tasks_declare_pr_rules[repair_merge_queue_failure], tests/executor/test_agent_inputs.py::test_the_seeded_merge_request_tasks_declare_pr_rules[describe_mr], tests/executor/test_prompts.py::test_an_in_place_pr_rules_note_reads_the_items_branch
origin: src/kraft/templates/models.py §AgentInput -- declared as `inputs: [pr_rules]` on the seeded merge-request tasks and delivered by `executor/dispatch.py` §dispatch_node through `prompts.pr_rules_note`, which names the file and never reads it (the context-injection boundary).

## REQ carried-findings-are-delivered-to-a-reviewing-task

A reviewing agent task SHALL be shown the findings its previous round
reported, each with its stable identity, so that it can report a reworded
repeat as the same finding.
enforced-by: tests/executor/test_agent_inputs.py::test_carried_findings_reach_only_a_task_that_declares_them[declared], tests/executor/test_agent_inputs.py::test_carried_findings_reach_only_a_task_that_declares_them[undeclared], tests/executor/test_agent_inputs.py::test_a_first_review_is_handed_no_history, tests/executor/test_agent_inputs.py::test_the_seeded_code_review_reads_the_review_package_through_its_method
origin: src/kraft/templates/models.py §AgentInput -- declared as `inputs: [carried_findings]` and delivered by `executor/dispatch.py` §dispatch_node through `prompts.carried_findings_note` -- the node's last measurement, under the tags `walk` then trusts in `findings.resolve_identity`. The seeded in-loop code review declares it.

## REQ continuity-note-is-delivered-to-a-resumed-reviewer

A reviewing agent task on its second or later session SHALL be pointed at its
own previous session's result and summary.
enforced-by: tests/executor/test_agent_inputs.py::test_a_resumed_reviewer_is_pointed_at_its_own_last_session[declared], tests/executor/test_agent_inputs.py::test_a_resumed_reviewer_is_pointed_at_its_own_last_session[undeclared], tests/executor/test_agent_inputs.py::test_a_first_review_is_handed_no_history, tests/executor/test_agent_inputs.py::test_the_seeded_code_review_reads_the_review_package_through_its_method
origin: src/kraft/templates/models.py §AgentInput -- declared as `inputs: [previous_review]` and delivered by `executor/dispatch.py` §dispatch_node through `prompts.previous_review_note` from the task's own last completed session (`prompts.last_review_session`). The seeded in-loop code review declares it.

## REQ resumed-escalation-preserves-original-runtime

When a manual escalation resumes an existing escalation session, it SHALL use
that session's original harness and runtime options. Changing them SHALL
require a new escalation session.
enforced-by: tests/test_escalate.py::test_a_resumed_escalation_keeps_its_original_runtime[resumed]

## REQ a-resumed-escalation-turn-writes-where-it-remembers

WHEN an escalation turn resumes a thread, the system SHALL give it the same
result file and session summary paths every earlier turn of that thread had,
SHALL start it with no result file left by an earlier turn, and SHALL keep each
earlier turn's result and summary readable from that turn's own session row.
enforced-by: tests/test_escalation_thread_files.py::test_a_resumed_turn_that_writes_where_it_remembers_is_done, tests/test_escalation_thread_files.py::test_a_turn_starts_with_no_result_file_from_the_last[after-upgrade], tests/test_escalation_thread_files.py::test_each_turns_result_and_summary_stay_readable_from_its_row
origin: src/kraft/escalate.py §thread_files -- Kraft-s7c04.54 option (b): a prompt note telling a resumed turn its paths were new did not stop a model that trusted its memory (b5afe84c), so the path it remembers is made the right one.

## REQ an-escalation-turn-hands-a-skip-to-the-person

The system SHALL tell every escalation turn, manual or automatic, that it is
not allowed to skip or abandon its work item itself, and SHALL give it the
exact commands that do, for the person to run.
enforced-by: tests/test_escalate_suggestion.py::test_an_escalation_turn_hands_a_skip_to_the_person[manual], tests/test_escalate_suggestion.py::test_an_escalation_turn_hands_a_skip_to_the_person[automatic], tests/test_escalate_suggestion.py::test_an_escalation_turn_hands_a_skip_to_the_person[paused]
origin: src/kraft/escalate.py §_HANDS_OFF -- Kraft-s7c04.67: no verb is pre-approved for an escalation agent.

## REQ builtin-task-references-code-owned-actions

A built-in task SHALL name its action through `ref`, and the system SHALL
reject a reference to an action Kraft does not support.
enforced-by: tests/templates/test_models.py::test_builtin_task_accepts_a_code_owned_ref, tests/templates/test_models.py::test_builtin_task_rejects_an_action_kraft_does_not_support, tests/templates/test_models.py::test_builtin_task_requires_a_ref

## REQ changed-test-scope-verification-is-a-typed-built-in-task

Verification of repository test scopes SHALL be an explicitly configured
typed built-in task and SHALL NOT depend on a node name or another implicit
template convention.
enforced-by: tests/executor/test_dispatch.py::test_each_task_kind_reaches_its_own_adapter, tests/executor/test_scopes.py::test_changed_test_scopes_run_all_scopes_when_nothing_matches, tests/executor/test_scopes.py::test_changed_test_scopes_run_under_a_node_not_named_verify

## REQ changed-test-scope-verification-selects-safely

The changed-test-scope task SHALL run every scope selected by changed paths.
When the changed paths are empty or do not match a configured scope, it SHALL
run every configured scope.
enforced-by: tests/executor/test_scopes.py::test_changed_test_scopes_run_all_scopes_when_nothing_matches, tests/executor/test_scopes.py::test_select_scopes_on_the_first_round_uses_the_whole_branch_diff

## REQ changed-test-scope-verification-is-sequential-by-default

The changed-test-scope task SHALL run selected scopes sequentially by default.
It MAY run scopes in bounded parallelism only when its configuration explicitly
requests it.
enforced-by: tests/executor/test_scopes.py::test_changed_test_scopes_run_sequentially_unless_configured_parallel

## REQ changed-test-scope-verification-aggregates-results

The changed-test-scope task SHALL await all selected scope results and report
one aggregate task result.
enforced-by: tests/executor/test_scopes.py::test_changed_test_scopes_report_one_aggregate_result

## REQ a-scope-command-names-one-scope

IF a command string could belong to more than one test scope identity, THEN the
system SHALL refuse the repository entry when it loads.
enforced-by: tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[empty], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[blank], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[unparsable], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[own-command-normalized], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[shared-command-differs], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[equals-another-command], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[equals-another-targeted-normalized], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[equals-an-area-setup], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[area-scope-vs-repo-scope], tests/test_config_targeted_command.py::test_an_entry_whose_commands_could_name_two_scopes_is_refused[equals-the-bare-test-commands]
origin: src/kraft/executor/dispatch.py §_run_changed_test_scopes

## REQ verification-runs-a-scopes-targeted-command

WHEN a selected scope declares a `targeted_command` and the round has a
changed-file list, the system SHALL run it in place of the scope's `command`,
with `KRAFT_TEST_BASE` and `KRAFT_CHANGED_FILES`.
enforced-by: tests/executor/test_targeted_scopes.py::test_a_scope_runs_its_targeted_command_in_place_of_the_full_one[a-diff], tests/executor/test_targeted_scopes.py::test_an_empty_diff_after_a_clean_round_runs_the_targeted_command_with_an_empty_list
origin: src/kraft/executor/dispatch.py §_run_changed_test_scopes

## REQ verification-runs-the-full-command-without-a-diff-or-by-suite

IF the round has no changed-file list, or the task's `suite` is `full`, THEN the
system SHALL run the scope's `command` and record why.
enforced-by: tests/executor/test_targeted_scopes.py::test_a_scope_runs_its_targeted_command_in_place_of_the_full_one[no-diff], tests/executor/test_targeted_scopes.py::test_a_scope_runs_its_targeted_command_in_place_of_the_full_one[suite-full]
origin: src/kraft/executor/dispatch.py §_run_changed_test_scopes

## REQ a-scope-is-one-scope-whichever-command-ran

The system SHALL report a session that ran a scope's targeted command as that
scope, and mark it targeted.
enforced-by: tests/executor/test_targeted_scopes.py::test_scope_results_reads_a_session_as_its_scope[targeted], tests/executor/test_targeted_scopes.py::test_scope_results_reads_a_session_as_its_scope[full], tests/executor/test_targeted_scopes.py::test_scope_results_reads_a_session_as_its_scope[dropped-from-config], tests/executor/test_targeted_scopes.py::test_scope_results_reads_a_session_as_its_scope[unreadable-table], tests/executor/test_targeted_scopes.py::test_scope_results_counts_a_scope_once_whichever_command_ran, tests/api/test_scope_runs.py::test_detail_scope_runs_maps_a_targeted_command_to_its_scope[picked-and-started], tests/api/test_scope_runs.py::test_detail_scope_runs_maps_a_targeted_command_to_its_scope[picked-not-started], tests/api/test_scope_runs.py::test_detail_scope_runs_maps_a_targeted_command_to_its_scope[targeted-then-full], tests/api/test_scope_runs.py::test_detail_scope_runs_maps_a_targeted_command_to_its_scope[config-since-dropped-it], tests/api/test_scope_runs.py::test_detail_test_result_marks_a_scope_that_ran_its_targeted_command
origin: src/kraft/executor/dispatch.py §_run_changed_test_scopes

## REQ carried-files-seed-a-worktree-from-one-source

WHERE a repository declares `carry`, the system SHALL copy the carried files
into a new worktree from one source only: the repository's newest saved copy
when it holds any of them, else the repository's checkout, never files from
both. It SHALL discard a copy taken from the checkout when a source file's size
or modification time changed while it was copied.
enforced-by: tests/test_builtins_carry.py::test_carry_set_takes_the_whole_set_from_one_source[saved-copy-wins-over-the-checkout], tests/test_builtins_carry.py::test_carry_set_takes_the_whole_set_from_one_source[checkout-when-nothing-is-saved], tests/test_builtins_carry.py::test_carry_set_takes_the_whole_set_from_one_source[cold-when-there-is-neither], tests/test_builtins_carry.py::test_carry_set_takes_the_whole_set_from_one_source[a-saved-copy-with-none-of-the-listed-files-is-no-saved-copy], tests/test_builtins_carry.py::test_a_checkout_copy_that_changed_while_it_was_copied_is_discarded[mtime], tests/test_builtins_carry.py::test_a_checkout_copy_that_changed_while_it_was_copied_is_discarded[size], tests/test_builtins_carry.py::test_a_checkout_copy_that_changed_while_it_was_copied_is_discarded[appeared]
origin: src/kraft/carried.py

## REQ carried-files-are-saved-only-by-a-passing-local-unsandboxed-round

WHERE a repository declares `carry`, the system SHALL save an item's carried
files as the repository's newest copy only after a changed-test-scope round of
`suite: targeted` in which every scope passed on this machine, for an item that
is neither sandboxed nor in place, and only when the round changed a carried
file. It SHALL write each save as a new generation made current by one atomic
rename.
enforced-by: tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[all-guards-hold], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[suite-full], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[sandboxed], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[remote-runner], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[a-failed-scope], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[no-results], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[an-in-place-or-member-folder], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[no-carry-declared], tests/executor/test_carried_save.py::test_a_round_saves_the_carried_files_only_when_every_guard_holds[files-not-touched-by-the-round], tests/test_carried.py::test_save_writes_a_generation_current_points_at, tests/test_carried.py::test_a_save_that_fails_midway_leaves_current_alone
origin: src/kraft/executor/dispatch.py §_save_carried

## REQ a-carried-copy-is-not-replaced-by-an-older-tree

WHERE a repository declares `carry`, the system SHALL NOT save an item's
carried files over a saved copy whose recorded base commit is a strict
descendant of the commit the item's branch forks from. It SHALL leave the
item's baseline as it was, and save as before when either commit is unrecorded
or git cannot order the two.
enforced-by: tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[a-newer-tree-replaces], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[an-older-tree-does-not], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[the-same-base-replaces], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[a-diverged-base-replaces], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[no-base-stored], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[a-base-git-does-not-know], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[no-base-given], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[git-missing], tests/test_carried.py::test_a_save_from_an_older_tree_leaves_the_newer_saved_copy[git-hangs], tests/executor/test_carried_save.py::test_dispatching_the_builtin_saves_what_its_command_wrote[targeted]
origin: src/kraft/carried.py

## REQ exec-node-orders-concurrent-task-groups

An execution node's `tasks` SHALL be one concurrent task group; its `steps`
SHALL be ordered groups whose tasks run concurrently within each group.
enforced-by: tests/templates/test_models.py::test_exec_node_tasks_are_one_concurrent_group_and_steps_are_ordered

## REQ exec-node-requires-one-execution-shape

An execution node SHALL define exactly one of `tasks` or `steps`.
enforced-by: tests/templates/test_models.py::test_exec_node_requires_one_execution_shape, tests/templates/test_models.py::test_exec_node_rejects_neither_execution_shape, tests/templates/test_models.py::test_exec_node_rejects_an_empty_task_group

## REQ task-group-shorthand-resolves-to-one-step

A `tasks` group, whether on an execution node, a recovery plan, or a fix loop,
SHALL resolve to one ordered step with the reserved identifier `main`. Every
resolved task SHALL therefore belong to an addressable step and every ordinary
execution path SHALL have the same shape. A dedicated fix-loop judge or stuck
escalation task SHALL take its container as its path segment, such as
`node.fix_loop.judge` and `node.escalation.task`. The reserved identifiers
`main`, `on_failure`, `fix_loop`, `judge`, `escalation`, `on_base_changed`,
`on_conflict`, and `on_merge_rejected` SHALL NOT be used as authored step identifiers, nor as the
identifier of a dedicated task that occupies a step position.
enforced-by: tests/templates/test_models.py::test_a_tasks_group_resolves_to_one_step_named_main, tests/templates/test_models.py::test_a_fix_loop_tasks_group_resolves_to_a_main_step_under_its_container, tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[main], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[on_failure], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[fix_loop], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[judge], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[escalation], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[on_base_changed], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[on_conflict], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_as_a_step_identifier[on_merge_rejected], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[main], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[on_failure], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[fix_loop], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[judge], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[escalation], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[on_base_changed], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[on_conflict], tests/templates/test_models.py::test_a_reserved_segment_is_rejected_for_the_dedicated_escalation_task[on_merge_rejected]
origin: docs/templates-v1-design.md "Resolution and execution" -- a fix loop's judge is a named slot whose own name is its canonical segment, so its authored id is never a path segment and the reserved rule does not apply to it; the escalation task's id does become a segment (`node.escalation.<id>`) and is checked.

## REQ gate-is-an-ordered-node

A human gate SHALL be represented by an ordered node with `kind: gate`; an
execution node SHALL NOT define `gate_after`.
enforced-by: tests/templates/test_models.py::test_node_kind_selects_gate_model, tests/templates/test_models.py::test_exec_node_cannot_define_gate_after, tests/templates/test_library.py::test_the_design_chain_keeps_gates_as_ordered_nodes, tests/executor/test_gates.py::test_gate_node_halts_until_approved, tests/executor/test_gates.py::test_a_gate_with_arbitrary_id_works_without_a_name_table

## REQ gate-owns-gate-behaviour

A gate node SHALL own gate-specific configuration, including its message,
timeout, reject target, auto-escalation, review artifact reference, and any
dedicated marker such as `chain_finalized`.
enforced-by: tests/templates/test_models.py::test_gate_node_owns_gate_configuration, tests/templates/test_models.py::test_exec_node_cannot_define_gate_only_fields, tests/executor/test_gates.py::test_a_gate_shows_the_artifact_its_own_field_names, tests/executor/test_gates.py::test_gate_rejection_follows_its_own_reject_to

## REQ resolved-chain-identifiers-are-unique

After resolution, node, step, and task occurrences SHALL each have a unique
canonical identifier across the complete chain, including recovery and
fix-loop plans. An authored node, step, or task identifier SHALL match
`[a-z][a-z0-9_-]*`, so that no identifier can contain the canonical path
separator, whitespace, or any other character that would make a resolved path
ambiguous.
enforced-by: tests/templates/test_models.py::test_an_identifier_that_would_make_a_path_ambiguous_is_rejected, tests/templates/test_models.py::test_duplicate_task_ids_in_one_step_are_rejected, tests/templates/test_models.py::test_duplicate_step_ids_in_one_node_are_rejected, tests/templates/test_models.py::test_duplicate_node_ids_in_a_chain_are_rejected, tests/templates/test_library.py::test_the_design_chain_resolves_to_its_documented_canonical_paths

## REQ component-identifiers-are-qualified-by-node-instance

When a reusable component supplies step or task identifiers, the resolved
chain SHALL assign a canonical identifier containing its complete execution
path. Ordinary execution uses `node.step.task`, including the resolved `main`
step for `tasks` shorthand. A recovery or fix plan includes its container,
such as `node.on_failure.step.task` or `node.fix_loop.step.task`. A dedicated
fix-loop judge or escalation task uses its container, such as
`node.fix_loop.judge` or `node.escalation.task`. This shall preserve global
uniqueness when a component is used more than once.
enforced-by: tests/templates/test_models.py::test_steps_keep_their_authored_identifiers_in_the_path, tests/templates/test_models.py::test_the_same_local_task_id_in_two_steps_gets_two_distinct_paths, tests/templates/test_models.py::test_recovery_and_fix_loop_reuse_of_a_local_id_stays_distinct, tests/templates/test_models.py::test_one_reusable_node_used_twice_keeps_its_paths_distinct, tests/templates/test_library.py::test_the_design_chain_resolves_to_its_documented_canonical_paths

## REQ component-extends-has-one-parent

WHEN a task, step, node or chain declares `extends`, the system SHALL resolve it against exactly one parent of its own kind and SHALL reject multiple parents, cross-namespace parents and cycles.
enforced-by: tests/templates/test_library.py::test_extends_rejects_more_than_one_parent, tests/templates/test_library.py::test_extends_rejects_a_cycle[component], tests/templates/test_library.py::test_extends_rejects_a_cycle[chain], tests/templates/test_library.py::test_extends_rejects_a_cross_namespace_parent[component], tests/templates/test_library.py::test_extends_rejects_a_cross_namespace_parent[chain-names-a-node], tests/templates/test_library.py::test_extends_rejects_an_unknown_parent[component], tests/templates/test_library.py::test_extends_rejects_an_unknown_parent[chain]
origin: docs/templates-v1-design.md "Library components" -- the task, step and node namespaces in `templates/library.py` §_merge_chain; a chain's parent is a chain, in `templates/extension.py` §apply.

## REQ an-extending-chain-is-its-parent-with-edits

WHEN a chain declares `extends`, the system SHALL resolve it as its parent chain's resolved nodes, in the parent's order, with the chain's `remove`, then `overrides`, then `add` applied.
enforced-by: tests/templates/test_extension.py::test_an_extending_chain_is_its_parent_with_edits[local], tests/templates/test_extension.py::test_an_extending_chain_is_its_parent_with_edits[addon-chain], tests/templates/test_extension.py::test_an_extending_chain_is_its_parent_with_edits[two-levels]
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chain-holds-no-nodes

IF a chain declares both `extends` and `nodes`, THEN the system SHALL refuse it.
enforced-by: tests/templates/test_extension.py::test_an_extending_chain_holds_no_nodes
origin: src/kraft/templates/library.py §_extend

## REQ edits-need-a-parent

IF a chain without `extends` declares `remove`, `add` or `overrides`, THEN the system SHALL refuse it, naming the key.
enforced-by: tests/templates/test_extension.py::test_edits_need_a_parent
origin: src/kraft/templates/library.py §expand_chain

## REQ an-extending-chain-follows-its-parent

WHEN a parent chain changes, the system SHALL resolve each chain that extends it against the changed parent, including nodes the parent added.
enforced-by: tests/templates/test_extension.py::test_a_node_the_parent_adds_reaches_the_extending_chain
origin: src/kraft/templates/library.py §_extend

## REQ an-extending-chains-edit-must-match

IF an extending chain removes a node its parent lacks, adds after a node that is not its parent's, adds a node whose id its parent has, or overrides a path its parent lacks, THEN the system SHALL refuse the chain and name the edit.
enforced-by: tests/templates/test_extension.py::test_an_edit_that_does_not_match_is_refused[remove], tests/templates/test_extension.py::test_an_edit_that_does_not_match_is_refused[add-after], tests/templates/test_extension.py::test_an_edit_that_does_not_match_is_refused[add-after-an-added-node], tests/templates/test_extension.py::test_an_edit_that_does_not_match_is_refused[add-id-taken], tests/templates/test_extension.py::test_an_edit_that_does_not_match_is_refused[override-path], tests/templates/test_extension.py::test_an_edit_that_does_not_match_is_refused[override-in-a-removed-node]
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chains-adds-follow-their-anchor-in-order

WHEN an extending chain adds several nodes after one node, the system SHALL place them directly after it in the order written.
enforced-by: tests/templates/test_extension.py::test_added_nodes_follow_their_anchor_in_written_order
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chain-keeps-the-final-gate

IF an extending chain removes its parent's `chain_finalized` gate, THEN the system SHALL refuse it.
enforced-by: tests/templates/test_extension.py::test_an_extending_chain_keeps_the_final_gate
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chain-holds-one-final-gate

IF an extending chain adds a `chain_finalized` gate to a parent that has one, written on the node or inherited through its `extends`, THEN the system SHALL refuse it.
enforced-by: tests/templates/test_extension.py::test_an_extending_chain_holds_one_final_gate[parent-has-one], tests/templates/test_extension.py::test_an_extending_chain_holds_one_final_gate[parent-has-none], tests/templates/test_extension.py::test_an_extending_chain_holds_one_final_gate[added-through-extends]
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chains-override-merges-like-extends

WHEN an extending chain overrides a path, the system SHALL merge the override onto that component by the `extends` merge rule, ancestor paths before descendant paths.
enforced-by: tests/templates/test_extension.py::test_an_override_merges_like_extends[task-profile-displaces-model], tests/templates/test_extension.py::test_an_override_merges_like_extends[fix-loop-limit], tests/templates/test_extension.py::test_an_override_merges_like_extends[list-replaces], tests/templates/test_extension.py::test_an_override_merges_like_extends[tasks-replaces-steps], tests/templates/test_extension.py::test_an_override_merges_like_extends[replacement-list-is-expanded], tests/templates/test_extension.py::test_an_override_merges_like_extends[fills-an-empty-slot]
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chains-override-keeps-identity

IF an extending chain's override sets `id`, `kind`, `extends` or `chain_finalized` on the component it names, or on a component the parent already has at any depth of its mappings, or sits under an ancestor override that replaces its list, THEN the system SHALL refuse it.
enforced-by: tests/templates/test_extension.py::test_an_override_cannot_change_identity[id], tests/templates/test_extension.py::test_an_override_cannot_change_identity[kind], tests/templates/test_extension.py::test_an_override_cannot_change_identity[extends], tests/templates/test_extension.py::test_an_override_cannot_change_identity[chain_finalized], tests/templates/test_extension.py::test_an_override_cannot_change_identity[nested-extends], tests/templates/test_extension.py::test_an_override_cannot_change_identity[under-a-replaced-list]
origin: src/kraft/templates/extension.py §apply

## REQ an-extending-chains-policy-only-tightens

IF an extending chain's `policy`, or a `policy` its override sets on a node, step or task, relaxes or clears what the parent sets there, THEN the system SHALL refuse it.
enforced-by: tests/templates/test_extension.py::test_an_extending_chains_policy_only_tightens[drops-a-deny], tests/templates/test_extension.py::test_an_extending_chains_policy_only_tightens[raises-a-cap], tests/templates/test_extension.py::test_an_extending_chains_policy_only_tightens[narrows], tests/templates/test_extension.py::test_an_extending_chains_policy_only_tightens[widens-allowed-tools], tests/templates/test_extension.py::test_an_extending_chains_policy_only_tightens[null-drops-a-limit], tests/templates/test_extension.py::test_an_extending_chains_policy_only_tightens[override-loosens-a-node]
origin: src/kraft/templates/extension.py §tighten

## REQ a-removed-pointer-target-is-named

IF an extending chain's result has a `reject_to` or `restart_from` naming a node the chain removed, THEN the system SHALL refuse it, naming the pointing node and the removal.
enforced-by: tests/templates/test_extension.py::test_a_removed_pointer_target_is_named[reject_to], tests/templates/test_extension.py::test_a_removed_pointer_target_is_named[restart_from], tests/templates/test_extension.py::test_a_removed_pointer_target_is_named[re-pointed-by-override]
origin: src/kraft/templates/extension.py §_refuse_removed_targets

## REQ an-extending-chain-fails-alone

IF an extending chain or its parent does not resolve, THEN the system SHALL report that chain alone, once, and SHALL resolve every other chain.
enforced-by: tests/templates/test_extension.py::test_an_extending_chain_fails_alone[bad-edit], tests/templates/test_extension.py::test_an_extending_chain_fails_alone[parent-broken]
origin: src/kraft/templates/library.py §_extend

## REQ an-extending-chain-pins-its-ancestors

WHEN an extending chain is resolved, the system SHALL pin every add-on whose chain it extends, directly or through a chain between.
enforced-by: tests/templates/test_extension.py::test_an_extending_chain_pins_its_ancestors, tests/addons/test_repo_library_extends.py::test_a_repo_library_chain_extends_an_addon_chain_it_lists[alias]
origin: src/kraft/templates/library.py §_pins

## REQ a-resolved-node-says-where-it-came-from

The system SHALL report, for each node of a resolved extending chain, whether it is inherited, added or overridden, and SHALL list the parent nodes it removed.
enforced-by: tests/templates/test_extension.py::test_a_resolved_node_says_where_it_came_from, tests/cli/test_templates.py::test_show_resolved_marks_where_each_node_came_from, tests/api/test_templates_inspection.py::test_the_resolved_chain_marks_where_each_node_came_from
origin: src/kraft/templates/library.py §provenance

## REQ a-chain-others-extend-is-not-deleted-or-renamed-silently

WHEN a draft deletes or renames a chain another chain extends, or edits it so a child no longer resolves, the system SHALL report each such child as a problem.
enforced-by: tests/drafts/test_resolve.py::test_a_chain_others_extend_reports_them[delete], tests/drafts/test_resolve.py::test_a_chain_others_extend_reports_them[rename], tests/drafts/test_resolve.py::test_a_chain_others_extend_reports_them[edit-breaks-a-child]
origin: src/kraft/drafts/resolve.py §_impact

## REQ extends-merges-objects-and-replaces-arrays

During `extends` resolution, mappings SHALL merge recursively, scalar values
including `null` SHALL replace inherited values, and arrays SHALL replace their
inherited arrays as a whole.
enforced-by: tests/templates/test_library.py::test_extends_replaces_arrays_wholesale_and_scalars_including_null, tests/templates/test_library.py::test_extends_merges_maps_recursively

## REQ extends-cannot-change-kind

A derived component SHALL NOT change the discriminated `kind` of its parent.
enforced-by: tests/templates/test_library.py::test_extends_cannot_change_the_parent_kind, tests/templates/test_library.py::test_extends_cannot_change_a_kind_inherited_further_up_the_chain

## REQ resolved-chain-is-validated-before-use

The system SHALL reject a chain with missing references, invalid overrides,
duplicate identifiers, or invalid cross-node references before it is used.
enforced-by: tests/templates/test_models.py::test_a_gate_reject_target_must_name_a_node_in_the_chain, tests/templates/test_models.py::test_a_gate_reject_target_cannot_name_a_later_node, tests/templates/test_models.py::test_a_gate_reject_target_cannot_name_a_gate, tests/templates/test_library.py::test_extends_rejects_an_unknown_parent[component], tests/templates/test_library.py::test_an_unknown_steering_reference_is_rejected, tests/templates/test_materialization.py::test_lint_reports_a_scope_its_chain_refuses_without_any_instance_ceiling
origin: docs/templates-v1-design.md "Resolution and execution" -- this covers missing references and cross-node reject targets here, including the `base-change-restart-target-is-backward` backward-reference rule applied to `reject_to`; duplicate identifiers are pinned under `resolved-chain-identifiers-are-unique`. Invalid per-scope policy overrides are refused by `ResolvedChain.check_scopes`, which lint and materialization share.

## REQ template-resolution-preserves-source-context

The template resolver SHALL retain source paths for inheritance and validation
errors so an author can identify the input that needs correction.
enforced-by: tests/templates/test_library.py::test_an_inheritance_error_names_the_file_and_the_component, tests/templates/test_library.py::test_a_schema_error_names_the_library_file_the_component_came_from, tests/templates/test_library.py::test_a_duplicate_identifier_error_names_the_container_and_the_id, tests/templates/test_extension.py::test_an_inherited_error_names_the_file_that_defined_it[inline-parent-node], tests/templates/test_extension.py::test_an_inherited_error_names_the_file_that_defined_it[library-node]

## REQ authored-resolved-and-materialized-chains-are-distinct

The system SHALL distinguish the authored template library, a reusable fully
resolved chain, and a per-work-item materialized chain snapshot.
enforced-by: tests/templates/test_materialization.py::test_the_resolved_chain_is_reusable_across_work_items, tests/templates/test_materialization.py::test_materialization_freezes_chain_policy_and_target

## REQ materialized-chain-is-immutable-work-item-input

A materialized chain SHALL contain effective policy values and intake-specific
decisions for one work item and SHALL NOT change as that item executes, except
by an approved chain revision or an applied item draft
(`revised-chain-is-what-every-later-reader-sees`).
enforced-by: tests/templates/test_materialization.py::test_materialization_freezes_chain_policy_and_target, tests/templates/test_materialization.py::test_a_materialized_chain_cannot_be_changed_while_the_item_executes, tests/store/test_chain_gates.py::test_a_materialized_chain_round_trips_through_the_work_item_row, tests/executor/test_gates.py::test_the_typed_override_is_a_read_time_view_and_does_not_touch_the_snapshot, tests/executor/test_dispatch.py::test_editing_the_library_after_intake_does_not_change_a_running_items_steering, tests/executor/test_dispatch.py::test_a_snapshot_without_frozen_steering_stops_for_a_human, tests/templates/test_item_policy.py::test_an_item_override_binds_the_scopes_it_addresses_and_touches_nothing_stored

## REQ steer-can-address-paused-agent-tasks-individually

An operator MAY provide distinct steering instructions to selected paused agent
tasks. A steer SHALL NOT target a non-agent task.
enforced-by: tests/executor/test_steer_targets.py::test_a_task_addressed_individually_gets_its_own_steer, tests/executor/test_steer_targets.py::test_a_steer_that_cannot_land_is_refused_naming_its_task[non-agent], tests/executor/test_steer_targets.py::test_a_steer_that_cannot_land_is_refused_naming_its_task[not-paused], tests/test_pause_resume.py::test_resume_addresses_its_steer_to_the_paused_agent_tasks[individual], tests/test_pause_resume.py::test_a_steer_aimed_at_a_non_agent_task_is_refused_naming_it

## REQ steer-defaults-to-all-paused-agent-tasks

When an operator resumes paused work with one unqualified steer, the system
SHALL deliver that instruction to every paused agent task; selected tasks MAY
instead receive individual instructions.
enforced-by: tests/executor/test_steer_targets.py::test_one_steer_reaches_every_paused_agent_task, tests/executor/test_steer_targets.py::test_a_task_that_was_not_paused_gets_no_default_steer, tests/test_pause_resume.py::test_resume_addresses_its_steer_to_the_paused_agent_tasks[one-steer-for-every-paused-agent]

## REQ resumed-agent-task-preserves-its-session-when-possible

When resuming a paused agent task, the system SHALL resume its durable session
when available, and otherwise restart that task with its original instruction
and any supplied steer.
enforced-by: tests/executor/test_steer_targets.py::test_a_paused_agent_task_resumes_its_own_session[the-log-names-it], tests/executor/test_steer_targets.py::test_an_agent_task_that_cannot_resume_restarts_with_its_instruction[no-provider-id], tests/executor/test_steer_targets.py::test_an_agent_task_that_cannot_resume_restarts_with_its_instruction[not-paused], tests/executor/test_steer_targets.py::test_an_agent_task_that_cannot_resume_restarts_with_its_instruction[before-a-retry], tests/test_pause_resume.py::test_pause_then_resume_with_a_steer_relaunches_the_task[resumes], tests/test_pause_resume.py::test_pause_then_resume_with_a_steer_relaunches_the_task[restarts]

## REQ steer-reaches-only-stopped-agentic-work

The system SHALL refuse a steer on a running work item, and on a paused work
item whose pause stopped no agent task, naming why. A steer SHALL NOT be
handed to whichever agent runs next in place of the work the pause stopped.
enforced-by: tests/test_pause_resume.py::test_steer_and_resume_are_refused_while_the_item_is_running, tests/test_pause_resume.py::test_a_pause_that_stopped_no_agent_task_takes_no_steer, tests/api/test_lifecycle.py::test_a_rebase_conflict_does_not_escalate_when_disarmed[resume]
origin: src/kraft/api/routes/lifecycle.py §paused_steer_refusal -- Kraft-5d3sy: steer works only on an item that is not running, and only when the current work is agentic; the paused agent session is resumed when its harness allows it, the steer injected, and the work continues. An item filed paused and never started stopped nothing, so its steer is a note to its first agent.

## REQ pause-is-a-work-item-control

An operator MAY pause a work item. The system SHALL NOT expose pause as a
task, step, or node control.
enforced-by: tests/test_operator_surface.py::test_pause_is_a_work_item_control_only, tests/test_pause_resume.py::test_pause_then_resume_with_a_steer_relaunches_the_task[restarts]

## REQ resume-preserves-completed-work

Resuming paused work SHALL continue from its saved execution point and SHALL
not rerun work that completed before the pause.
enforced-by: tests/executor/test_entry_paths.py::test_a_walk_given_no_position_starts_at_the_items_cursor[plain], tests/executor/test_entry_paths.py::test_a_walk_given_no_position_starts_at_the_items_cursor[fix-loop], tests/executor/test_entry_paths.py::test_crash_resume_keeps_the_steps_that_completed[plain], tests/executor/test_entry_paths.py::test_crash_resume_keeps_the_steps_that_completed[fix-loop], tests/test_pause_resume.py::test_resume_leaves_the_position_to_the_walk, tests/test_rate_limit_retry.py::test_a_rate_limit_relaunch_leaves_the_position_to_the_walk, tests/test_waits.py::test_a_reentry_resumes_at_the_waiting_step, tests/executor/test_entry_paths.py::test_crash_resume_dispatches_a_sibling_the_crash_never_started

## REQ resume-does-not-consume-a-retry-attempt

Resuming a paused work item SHALL NOT spend a retry attempt: no fix-loop or
gate reject-loop counter SHALL change because of the resume itself.
enforced-by: tests/api/test_lifecycle.py::test_resume_does_not_consume_a_retry_attempt
origin: src/kraft/store/work_items.py §resume_work_item -- carried from the retired legacy gate spec (Kraft-bqlld): a human-initiated interruption is not a failure, so resuming leaves `retry_counters` alone.

## REQ only-a-person-resets-a-cap-counter

WHEN a work item is retried, the system SHALL reset its fix-loop, gate
reject-loop, CI-infra, stuck-escalation and base-change counters only if a
person asked for the retry (not a Kraft worker, an MCP assistant, an
escalation turn or the rate-limit relaunch), and SHALL record the counters it
reset, with their counts, in a `cap_counters_reset` event.
enforced-by: tests/api/test_lifecycle.py::test_only_a_persons_retry_resets_a_cap_counter[person], tests/api/test_lifecycle.py::test_only_a_persons_retry_resets_a_cap_counter[worker], tests/api/test_lifecycle.py::test_only_a_persons_retry_resets_a_cap_counter[mcp-assistant], tests/executor/test_escalation.py::test_an_escalations_own_retry_resets_no_cap_counter, tests/test_rate_limit_retry.py::test_a_relaunch_resets_no_cap_counter, tests/store/test_forks.py::test_a_retry_no_person_asked_for_clears_no_counter, tests/store/test_counters.py::test_a_retry_no_person_asked_for_clears_no_counter, tests/skills/test_gate_review.py::test_fixed_verdicts_across_an_agent_retry_still_breach_the_reject_loop[agent], tests/skills/test_gate_review.py::test_fixed_verdicts_across_an_agent_retry_still_breach_the_reject_loop[person], tests/executor/test_door_conflict.py::test_a_resolved_conflicts_restart_resets_cap_counters_only_for_a_person[a-persons-retry-clears-them], tests/executor/test_door_conflict.py::test_a_resolved_conflicts_restart_resets_cap_counters_only_for_a_person[an-agents-retry-keeps-them]
origin: src/kraft/executor/retry.py -- Kraft-s7c04.22: an agent-initiated retry deleted the gate's reject-loop counter, so a cap meant to bound agents was one they could reset.

## REQ task-retry-reruns-that-task-and-later-work

Retrying a task SHALL rerun that task, preserve completed sibling tasks in its
concurrent step, and rerun subsequent steps and nodes.
enforced-by: tests/executor/test_retry_scopes.py::test_task_retry_reruns_only_task_then_later_work, tests/templates/test_forks.py::test_a_task_retry_preserves_its_step_siblings_and_nothing_wider

## REQ step-retry-reruns-that-step-and-later-work

Retrying a step SHALL rerun every task in that step and rerun subsequent steps
and nodes.
enforced-by: tests/executor/test_retry_scopes.py::test_step_retry_reruns_all_step_tasks_then_later_work, tests/executor/test_retry_scopes.py::test_a_later_step_retry_keeps_the_steps_before_it

## REQ node-retry-reruns-that-node-and-later-work

Retrying an execution node SHALL rerun that node and every subsequent node.
enforced-by: tests/executor/test_retry_scopes.py::test_node_retry_reruns_that_node_and_later_work

## REQ work-item-restart-reruns-the-complete-chain

Restarting a work item SHALL rerun its chain from the first node.
enforced-by: tests/executor/test_retry_scopes.py::test_work_item_restart_reruns_the_complete_chain, tests/api/test_retry_paths.py::test_a_retry_hands_its_target_to_the_fork[restart]

## REQ retry-can-target-completed-work

An operator MAY retry a task, step, or execution node that completed earlier
in the work item's run.
enforced-by: tests/executor/test_retry_scopes.py::test_retry_can_target_completed_work, tests/api/test_retry_paths.py::test_a_retry_hands_its_target_to_the_fork[completed-node], tests/store/test_forks.py::test_a_rerun_node_completes_again_in_its_fork

## REQ retry-creates-an-immutable-run-fork

A retry SHALL preserve prior run data and create a new immutable run fork for
the retried work and its invalidated downstream work.
enforced-by: tests/store/test_forks.py::test_retry_creates_a_fork_and_preserves_prior_run_data, tests/store/test_forks.py::test_a_run_fork_is_immutable[update], tests/store/test_forks.py::test_a_run_fork_is_immutable[delete], tests/test_db_migrations.py::test_a_fresh_schema_and_a_fully_migrated_one_agree, tests/executor/test_retry_scopes.py::test_every_retry_is_its_own_fork, tests/store/test_forks.py::test_the_item_runs_its_forks_copy_of_the_chain

## REQ retry-reopens-invalidated-gates

A retry SHALL reopen every gate in its invalidated downstream scope. Gate
decisions before the retry target SHALL remain in effect.
enforced-by: tests/store/test_forks.py::test_retry_reopens_downstream_gates_only, tests/executor/test_retry_scopes.py::test_node_retry_reruns_that_node_and_later_work, tests/executor/test_retry_scopes.py::test_a_retry_after_a_gate_keeps_its_decision

## REQ a-retry-closes-the-gate-it-waits-at

WHEN a retry claims an item that waits at a gate, the system SHALL close that
gate in the same write, so that a door that checks for a pending gate after the
claim finds none until the walk asks it again.
enforced-by: tests/api/test_retry_paths.py::test_a_retry_at_a_pending_gate_closes_it
origin: src/kraft/api/routes/lifecycle.py §_claim_closing_the_gate

## REQ an-approval-a-retry-overtook-is-refused

IF a retry closes the gate between a person's approval being checked and being
written, THEN the system SHALL refuse the approval and SHALL NOT record it.
enforced-by: tests/api/test_gates.py::test_a_decision_a_retry_overtook_is_refused[approve-while-its-walk-is-cancelled]
origin: src/kraft/api/routes/gates.py §approve_gate

## REQ a-rejection-a-retry-overtook-is-refused

IF a retry closes the gate between a person's rejection being checked and being
written, THEN the system SHALL refuse the rejection, SHALL NOT record it, and
SHALL NOT count it against the gate's reject loop.
enforced-by: tests/api/test_gates.py::test_a_decision_a_retry_overtook_is_refused[reject-while-its-walk-is-cancelled]
origin: src/kraft/executor/gates.py §apply_rejection

## REQ a-gate-decision-never-pauses-a-retrys-re-run

IF a retry closes the gate before a person's approval or rejection pauses the
gate's live sessions, THEN the system SHALL refuse the decision, SHALL leave
the item's status as the retry left it, and SHALL still stop those sessions.
enforced-by: tests/api/test_gates.py::test_a_decision_a_retry_overtook_is_refused[approve-while-its-sessions-pause], tests/api/test_gates.py::test_a_decision_a_retry_overtook_is_refused[reject-while-its-sessions-pause]
origin: src/kraft/api/routes/lifecycle.py §_stop_live_sessions

## REQ a-skip-a-retry-overtook-is-refused

IF a retry claims the item between a person's skip reading its status and the
skip pausing the final gate's live sessions or claiming the item, THEN the
system SHALL refuse the skip, SHALL NOT record the node, task or step skipped,
SHALL leave the item's status as the retry left it, and SHALL still stop those
sessions.
enforced-by: tests/api/test_skip.py::test_a_skip_a_retry_overtook_is_refused[while-its-reviewer-pauses], tests/api/test_skip.py::test_a_skip_a_retry_overtook_is_refused[while-it-claims], tests/api/test_skip.py::test_a_skip_a_retry_overtook_is_refused[while-a-task-skip-claims]
origin: src/kraft/api/routes/lifecycle.py §skip_work_item

## REQ a-retry-stops-a-reviewer-no-walk-is-behind

WHEN a person retries an item while a gate's reviewer is still at work on it
with no walk behind it, as a restart leaves one, the system SHALL stop that
reviewer before the retry's re-run starts.
enforced-by: tests/api/test_escalate.py::test_a_strangers_retry_stops_what_still_runs_on_the_stop_and_proceeds[gate-reviewer]
origin: src/kraft/api/routes/lifecycle.py §_retry

## REQ a-door-waits-for-a-stopped-sessions-exit

WHILE a session a restart adopted has been stopped but its task is still
finishing (closing its sandbox, syncing its refs, sweeping the worktree), the
system SHALL NOT start a walk or an agent in the item's worktree through an
approval, rejection, retry, resume, skip or escalation: the door SHALL wait a
bounded time for it and, if it is still finishing, SHALL refuse without
starting anything. A stop the door itself already made stands.
enforced-by: tests/api/test_deps_stopped_exits.py::test_a_door_waits_for_a_stopped_sessions_exit_and_refuses_only_one_still_at_it[exits-within-the-wait], tests/api/test_deps_stopped_exits.py::test_a_door_waits_for_a_stopped_sessions_exit_and_refuses_only_one_still_at_it[still-exiting], tests/api/test_deps_stopped_exits.py::test_a_door_waits_for_a_stopped_sessions_exit_and_refuses_only_one_still_at_it[not-stopped], tests/api/test_deps_stopped_exits.py::test_a_door_waits_for_a_stopped_sessions_exit_and_refuses_only_one_still_at_it[an-escalations-cleanup], tests/api/test_deps_stopped_exits.py::test_a_door_that_stops_a_session_waits_for_its_exit[approve-exits-after-the-stop], tests/api/test_deps_stopped_exits.py::test_a_door_that_stops_a_session_waits_for_its_exit[approve-still-exiting], tests/api/test_deps_stopped_exits.py::test_a_door_that_stops_a_session_waits_for_its_exit[retry-exits-after-the-stop], tests/api/test_deps_stopped_exits.py::test_a_door_that_stops_a_session_waits_for_its_exit[retry-still-exiting], tests/api/test_deps_stopped_exits.py::test_a_door_that_stops_a_session_waits_for_its_exit[retry-over-a-strangers-turn-still-exiting], tests/api/test_lifecycle_doors.py::test_a_door_takes_only_the_states_this_table_lists[approve], tests/api/test_lifecycle_doors.py::test_a_door_takes_only_the_states_this_table_lists[reject], tests/api/test_lifecycle_doors.py::test_a_door_takes_only_the_states_this_table_lists[retry], tests/api/test_lifecycle_doors.py::test_a_door_takes_only_the_states_this_table_lists[resume], tests/api/test_lifecycle_doors.py::test_a_door_takes_only_the_states_this_table_lists[skip], tests/api/test_lifecycle_doors.py::test_a_door_takes_only_the_states_this_table_lists[escalate]
origin: src/kraft/api/deps.py §refuse_while_a_stopped_session_exits

## REQ a-cancelled-skip-leaves-a-retrys-claim-standing

WHEN a skip request is cancelled while its claim on the item is in flight,
the system SHALL act on that claim's answer: an item a retry claimed first
SHALL stay the retry's, and the skip SHALL NOT stop it.
enforced-by: tests/api/test_skip.py::test_a_skip_cancelled_as_a_retry_takes_the_item_leaves_it_the_retrys[node], tests/api/test_skip.py::test_a_skip_cancelled_as_a_retry_takes_the_item_leaves_it_the_retrys[task]
origin: src/kraft/api/routes/lifecycle.py §skip_work_item

## REQ an-adopted-writer-a-person-stopped-keeps-no-outputs

WHEN a person stops a writer session a restart adopted, the system SHALL NOT
keep that writer's outputs for later readers, however its process then ends.
enforced-by: tests/worker/test_reattach_outputs.py::test_a_writer_a_person_stopped_keeps_nothing
origin: src/kraft/worker/reattach.py §_exit_from_file

## REQ a-node-skip-is-durable-when-it-returns

WHEN a node skip returns, the system SHALL have moved the item's cursor to the node after the skipped
one, so that a pause, cancel or restart before the next walk runs does not rerun the skipped node. The
chain's last node has no next node: its skip leaves the cursor there, and a walk from the cursor (a
person's resume, a crash resume) SHALL count that node passed rather than run it again. A walk past it
that stops first (a set-up failure, a blocked bead, the door's rebase conflict) SHALL stop on that node
without entering it, so the skip still stands. Any other node the cursor stands on, a skip of it older
than the cursor's move notwithstanding, is run.
enforced-by: tests/api/test_skip.py::test_a_node_skip_moves_the_cursor_before_its_walk_runs[paused], tests/api/test_skip.py::test_a_node_skip_moves_the_cursor_before_its_walk_runs[restarted], tests/executor/test_resuming.py::test_a_skipped_last_node_is_not_walked_again[the-last-node-crash-resume], tests/executor/test_resuming.py::test_a_skipped_last_node_is_not_walked_again[the-last-node-walk-from-the-cursor], tests/executor/test_resuming.py::test_a_skipped_last_node_is_not_walked_again[a-node-the-cursor-came-back-to-crash-resume], tests/executor/test_resuming.py::test_a_skipped_last_node_is_not_walked_again[a-node-the-cursor-came-back-to-walk-from-the-cursor], tests/executor/test_resuming.py::test_a_walk_past_a_skipped_last_node_stops_without_entering_it[setup-fails], tests/executor/test_resuming.py::test_a_walk_past_a_skipped_last_node_stops_without_entering_it[bead-blocked], tests/executor/test_resuming.py::test_a_walk_past_a_skipped_last_node_stops_without_entering_it[rebase-conflict], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[never-reached], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[entered], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[skipped-after-entering], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[skipped-unentered], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[entered-again], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[a-fork-after-the-skip], tests/store/test_chain_gates.py::test_passed_by_skip_is_a_skip_newer_than_entering_in_the_fork[another-node-entered]
origin: src/kraft/store/chain.py §skip_node

## REQ a-node-skip-walks-on-once-its-stopped-sessions-have-left

WHEN a node skip stops sessions a restart adopted, the system SHALL hold the item's slot for the walk past
the node at once and SHALL start that walk only once those sessions' tasks have finished leaving the
worktree, whether or not a resumed walk was waiting on them.
enforced-by: tests/api/test_skip.py::test_a_node_skip_starts_its_walk_once_the_sessions_it_stopped_have_left[no-walk-behind-it], tests/api/test_skip.py::test_a_node_skip_starts_its_walk_once_the_sessions_it_stopped_have_left[its-resumed-walk], tests/api/test_deps_stopped_exits.py::test_a_held_walk_starts_when_the_tasks_finish_and_surfaces_how_they_end[crash]
origin: src/kraft/api/routes/lifecycle.py §skip_work_item

## REQ a-node-skip-with-no-adopted-session-starts-its-walk-at-once

WHEN a node skip finds no session a restart adopted still leaving, the system SHALL start the walk past the
node without waiting.
enforced-by: tests/api/test_skip.py::test_a_node_skip_starts_its_walk_once_the_sessions_it_stopped_have_left[no-adopted-session]
origin: src/kraft/api/routes/lifecycle.py §skip_work_item

## REQ a-resumed-walk-is-stopped-by-its-adopted-sessions-crash

WHILE a resumed walk waits for a session a restart adopted, a door that cancels the walk SHALL NOT cancel
that session's task, and an error that task raises SHALL still reach the walk.
enforced-by: tests/executor/test_resuming.py::test_cancelling_the_resumed_walk_leaves_an_adopted_sessions_task_running, tests/executor/test_resuming.py::test_an_adopted_sessions_crash_reaches_the_resumed_walk
origin: src/kraft/executor/resuming.py §reconcile_current_node

## REQ a-gate-decision-waits-for-a-stopped-session-leaving

WHEN a person approves or rejects a gate while a session a restart adopted and a door stopped is still
leaving the worktree, the system SHALL answer 409 after the wait and SHALL decide nothing.
enforced-by: tests/api/test_deps_stopped_exits.py::test_approve_and_reject_wait_for_a_stopped_session_nothing_live_hides[approve-body0], tests/api/test_deps_stopped_exits.py::test_approve_and_reject_wait_for_a_stopped_session_nothing_live_hides[reject-body1]
origin: src/kraft/api/routes/gates.py §approve_gate

## REQ a-takeover-is-refused-while-a-stopped-session-leaves

IF a session a restart adopted and a door stopped is still leaving the item's worktree, THEN the system SHALL
refuse a takeover as the item's last session still stopping.
enforced-by: tests/test_takeover.py::test_prepare_refuses[adopted-task-leaving], tests/api/test_lifecycle_takeover.py::test_takeover_is_refused_while_a_stopped_adopted_session_still_leaves
origin: src/kraft/takeover.py §prepare

## REQ a-queued-start-waits-while-a-stopped-session-leaves

WHILE a session a restart adopted and a door stopped is still leaving an item's worktree, the system SHALL NOT
replay a start queued for that item and SHALL keep its place.
enforced-by: tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[retry], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[resume], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[continue], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[start], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[self_retry], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[escalate], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[follow_up], tests/test_start_queue.py::test_a_queued_start_waits_while_a_stopped_session_of_its_item_leaves[reply]
origin: src/kraft/start_queue.py §tick

## REQ ending-an-item-first-ends-its-adopted-sessions

WHEN abandon or archive removes an item's worktree or folders, the system SHALL first kill the process group
of any adopted session whose process still runs (whatever its row's status), wait a bounded time for the adopted tasks to finish (cancelling any still running) and for
their in-flight thread work, so none writes into what is removed.
enforced-by: tests/api/test_archive.py::test_archiving_or_abandoning_ends_a_stopped_sessions_exit_first[archive], tests/api/test_archive.py::test_archiving_or_abandoning_ends_a_stopped_sessions_exit_first[abandon], tests/api/test_deps_stopped_exits.py::test_ending_adopted_sessions_kills_a_live_ones_group_before_cancelling_its_task[live-row], tests/api/test_deps_stopped_exits.py::test_ending_adopted_sessions_kills_a_live_ones_group_before_cancelling_its_task[stopped-row], tests/api/test_deps_stopped_exits.py::test_ending_adopted_sessions_waits_for_thread_work_a_cancel_cannot_stop, tests/api/test_deps_stopped_exits.py::test_ending_adopted_sessions_waits_for_a_task_inside_unregistered_thread_work
origin: src/kraft/api/deps.py §end_adopted

## REQ an-adopted-session-a-person-stopped-is-killed

WHEN a person stops a local session a restart adopted and its process is
still running after the interrupt has had time to take effect, the system
SHALL terminate it as it terminates a session it launched, rather than leave
it running in the item's worktree until it ends by itself. A remote session
SHALL be left to deliver its result.
enforced-by: tests/worker/test_reattach_stopped.py::test_an_adopted_session_a_person_stopped_is_killed_if_it_ignores_the_interrupt[local], tests/worker/test_reattach_stopped.py::test_an_adopted_session_a_person_stopped_is_killed_if_it_ignores_the_interrupt[remote-left-to-deliver]
origin: src/kraft/worker/reattach.py §_adopt

## REQ an-adopted-escalations-retry-is-the-items-own-walk

WHEN an escalation turn a restart adopted ends having asked to retry its
item, the system SHALL run that retry as the item's own walk, which a pause,
retry, abandon or other door stops and beside which no second walk starts.
WHEN a person stopped that turn, the system SHALL NOT run its retry.
enforced-by: tests/api/test_startup.py::test_an_adopted_escalations_retry_runs_as_its_items_own_task, tests/worker/test_reattach_escalation.py::test_reattach_resumes_a_deferred_self_retry_left_by_an_escalation_turn[adopted-as-the-items-task], tests/worker/test_reattach_escalation.py::test_reattach_resumes_a_deferred_self_retry_left_by_an_escalation_turn[resolved-from-file-as-the-items-task], tests/worker/test_reattach_escalation.py::test_reattach_resumes_a_deferred_self_retry_left_by_an_escalation_turn[adopted-stopped-by-a-person], tests/worker/test_reattach_escalation.py::test_reattach_resumes_a_deferred_self_retry_left_by_an_escalation_turn[resolved-from-file-whose-hold-crashes]
origin: src/kraft/api/startup.py §_spawn_escalation_retry

## REQ retry-overrides-are-policy-bounded

An operator MAY change task configuration or policy for a retry when the
change is valid for that task and within the applicable policy bounds. A retry
SHALL NOT change the chain's structure, identifiers, order, or task kinds.
enforced-by: tests/templates/test_retry_override.py::test_a_task_override_narrows_the_task_and_is_written_into_its_scope, tests/templates/test_retry_override.py::test_an_override_the_task_or_its_policy_bounds_refuse_names_its_field[widens-the-inherited-allowlist], tests/templates/test_retry_override.py::test_an_override_the_task_or_its_policy_bounds_refuse_names_its_field[renames-the-task], tests/templates/test_retry_override.py::test_an_override_the_task_or_its_policy_bounds_refuse_names_its_field[changes-the-task-kind], tests/templates/test_retry_override.py::test_an_override_the_task_or_its_policy_bounds_refuse_names_its_field[adds-structure], tests/templates/test_retry_override.py::test_a_harness_change_is_held_to_the_paths_allowed_harnesses, tests/api/test_retry_paths.py::test_an_override_within_bounds_is_applied_to_the_fork, tests/api/test_retry_paths.py::test_an_override_out_of_bounds_forks_nothing, tests/api/test_retry_paths.py::test_a_retry_the_route_cannot_honour_is_refused_naming_the_field[override-changes-the-kind], tests/api/test_retry_paths.py::test_a_retry_the_route_cannot_honour_is_refused_naming_the_field[override-policy-of-the-wrong-type], tests/templates/test_forks.py::test_a_validated_override_is_the_forks_copy_and_its_record, tests/api/test_retry_paths.py::test_a_deferred_self_retry_carries_the_validated_override, tests/api/test_retry_paths.py::test_a_deferred_self_retry_refuses_an_override_out_of_bounds, tests/executor/test_escalation.py::test_a_self_retry_applies_the_override_it_carried, tests/templates/test_item_policy.py::test_a_retry_is_bounded_by_the_items_own_layer
origin: src/kraft/templates/retry.py §validate_retry_override -- the validation half. The retry route validates with it before the claim and forks nothing on a refusal, and the fork stores the validator's copy of the chain as its own materialization (`api/routes/lifecycle.py` §_retry_override, `templates/forks.py` §RunFork.from_retry).

## REQ task-step-and-node-are-skippable-by-default

An operator MAY skip a task, step, or node unless that component explicitly
disallows skipping.
enforced-by: tests/templates/test_forks.py::test_every_component_is_skippable_unless_it_says_otherwise[build.compile.lint-True], tests/templates/test_forks.py::test_every_component_is_skippable_unless_it_says_otherwise[build.compile.cc-False], tests/api/test_skip.py::test_skipping_a_task_or_step_records_it_and_walks_on_from_the_cursor[task], tests/api/test_skip.py::test_a_node_that_disallows_skipping_is_not_skipped[current-node], tests/api/test_skip.py::test_a_task_that_disallows_skipping_is_not_skipped, tests/api/test_skip.py::test_a_pending_gate_that_disallows_skipping_is_not_skipped

## REQ skip-stops-only-the-selected-scope

Before applying a skip, the system SHALL stop active work only within the
selected task, step, or node. Skipping a task SHALL NOT skip its sibling
tasks; an operator MAY skip the step when they intend to skip the group.
enforced-by: tests/executor/test_skip_scopes.py::test_skip_task_does_not_skip_sibling, tests/api/test_skip.py::test_skipping_a_task_stops_only_its_own_session, tests/store/test_forks.py::test_the_sessions_under_a_path_stop_at_its_separator

## REQ read-only-step-or-node-is-verified

A step or execution node MAY declare `read_only: true`. The system SHALL
record the worktree of every repository in the checkout (HEAD, status without
ignored files, and a hash of the diff against HEAD) before the step's tasks, or
the node's own steps, run and SHALL compare after they settle. Any change SHALL
stop the work item for a human, naming the changed files, and SHALL NOT count
as a task failure that recovery or a fix loop spends on.
enforced-by: tests/executor/test_read_only.py::test_a_read_only_step_whose_agent_edits_a_tracked_file_stops_naming_it[worktree-edit-swept], tests/executor/test_read_only.py::test_an_untracked_file_is_a_change_and_an_ignored_one_is_not[untracked], tests/executor/test_read_only.py::test_an_untracked_file_is_a_change_and_an_ignored_one_is_not[ignored], tests/executor/test_read_only.py::test_a_step_that_is_not_read_only_is_not_checked, tests/executor/test_read_only.py::test_a_read_only_node_is_checked_around_all_of_its_steps, tests/executor/test_read_only.py::test_a_read_only_step_over_workspace_members_names_the_member_file, tests/executor/test_read_only.py::test_a_sandboxed_read_only_step_that_plants_a_repository_is_not_read_by_host_git, tests/executor/test_read_only.py::test_a_read_only_step_whose_agent_edits_a_tracked_file_stops_naming_it[in-place-commit], tests/executor/test_read_only.py::test_a_persons_edit_during_an_in_place_read_only_step_is_not_a_violation
origin: src/kraft/executor/read_only.py (Kraft-q2zvw)

## REQ a-read-only-scopes-agent-is-told-to-change-nothing

WHEN the system launches an agent task in a read_only step, or in one of a read_only node's own steps, it SHALL give it the read-only contract, not the contract that tells it to commit and run tests.
enforced-by: tests/executor/test_read_only.py::test_an_agent_in_a_read_only_scope_is_launched_with_the_read_only_contract[step], tests/executor/test_read_only.py::test_an_agent_in_a_read_only_scope_is_launched_with_the_read_only_contract[node], tests/executor/test_read_only.py::test_an_agent_in_a_read_only_scope_is_launched_with_the_read_only_contract[neither], tests/executor/test_read_only.py::test_an_agent_in_a_read_only_scope_is_launched_with_the_read_only_contract[a-handler-of-a-read-only-node], tests/adapters/test_agent_context.py::test_a_read_only_launch_is_told_to_change_nothing_and_to_be_in_a_copy_only_in_one[read-only-in-the-persons-checkout]
origin: src/kraft/executor/dispatch.py §_launch_agent

## REQ kraft-lite-freezes-read-only-as-kraft-resolves-it

The Kraft Lite plugin SHALL freeze `read_only` on each exec node and each step as Kraft resolves it.
enforced-by: tests/plugins/test_kraft_lite_parity.py::test_resolution_matches_kraft[default], tests/plugins/test_kraft_lite_parity.py::test_resolution_matches_kraft[ship]
origin: plugins/kraft-lite/kl_chains.py

## REQ kraft-lite-state-reports-read-only

The Kraft Lite plugin's `state` SHALL report `read_only` for the node and for each step it lists.
enforced-by: plugins/kraft-lite/tests/test_walk_end_to_end.py::test_state_reports_steps_and_dispatch
origin: plugins/kraft-lite/kl.py §_state

## REQ read-only-is-refused-on-a-task

A task SHALL NOT declare `read_only`. The refusal SHALL point to the step:
tasks in a step share one worktree, so a task-level check would fail on a
sibling's writes.
enforced-by: tests/executor/test_read_only.py::test_a_task_level_read_only_is_refused_pointing_at_the_step

## REQ read-only-is-refused-with-a-fix-loop

An execution node that declares a `fix_loop` SHALL NOT be `read_only`, and
neither a fix loop, an `on_conflict` handler nor an `on_merge_rejected` repair,
nor any step of one, SHALL be `read_only`: they write by design.
enforced-by: tests/executor/test_read_only.py::test_a_node_with_a_fix_loop_cannot_be_read_only, tests/executor/test_read_only.py::test_a_recovery_or_fix_loop_step_cannot_be_read_only[fix_loop], tests/executor/test_read_only.py::test_a_recovery_or_fix_loop_step_cannot_be_read_only[on-conflict], tests/executor/test_read_only.py::test_a_recovery_or_fix_loop_step_cannot_be_read_only[merge-rejection-repair], tests/executor/test_read_only.py::test_a_recovery_or_fix_loop_step_cannot_be_read_only[a-read-only-repair-plan]

## REQ a-read-only-on-failure-plan-is-checked-step-by-step

WHERE an `on_failure` plan declares `read_only`, or every one of its steps
does, the system SHALL verify each of the plan's steps -- the `main` step a
`tasks` plan becomes included -- as a `read_only` step, and SHALL stop the
work item for a human, naming the step and the changed files, when one
changes the worktree.
enforced-by: tests/executor/test_read_only.py::test_a_read_only_recovery_is_checked_like_any_read_only_step[the-plan-says-so], tests/executor/test_read_only.py::test_a_read_only_recovery_is_checked_like_any_read_only_step[its-step-says-so], tests/templates/test_failure_controls.py::test_a_read_only_on_failure_may_share_a_node_with_on_merge_rejected[node], tests/templates/test_failure_controls.py::test_a_read_only_on_failure_may_share_a_node_with_on_merge_rejected[every-step]
origin: src/kraft/templates/models.py §RecoveryPlan -- the owner's ruling: a merge node may carry an `on_failure` only when it cannot commit, so the read_only check is what the merge node's safety rests on.

## REQ on-failure-runs-outside-the-read-only-check

An `on_failure` handler SHALL run outside a read_only step's check. The retry
of the step's tasks that follows a recovery SHALL be checked again.
enforced-by: tests/executor/test_read_only.py::test_a_recovery_writes_outside_the_check_and_the_retry_it_leads_to_inside_it

## REQ manual-completion-is-an-explicit-work-item-terminal-action

An operator MAY explicitly mark a work item complete. The action SHALL require
a reason, stop active work, record an audit event, and prevent further chain
execution.
enforced-by: tests/api/test_terminal_actions.py::test_a_terminal_action_requires_a_reason[missing-complete], tests/api/test_terminal_actions.py::test_a_terminal_action_ends_the_item_and_records_why[complete], tests/api/test_terminal_actions.py::test_a_terminal_action_stops_active_work[complete], tests/test_operator_surface.py::test_a_terminal_action_is_a_work_item_action_that_needs_a_reason[complete], tests/api/test_terminal_actions.py::test_manual_completion_closes_beads_only_when_asked[by-default], tests/api/test_terminal_actions.py::test_manual_completion_closes_beads_only_when_asked[opted-in], tests/api/test_terminal_actions.py::test_no_door_runs_an_ended_items_chain_again[approve-complete], tests/api/test_terminal_actions.py::test_no_door_runs_an_ended_items_chain_again[reject-complete], tests/api/test_terminal_actions.py::test_ending_an_item_closes_its_pending_gate[complete], tests/executor/test_entry_paths.py::test_no_entry_into_the_walk_runs_an_ended_item[walk-complete-completed], tests/executor/test_entry_paths.py::test_no_entry_into_the_walk_runs_an_ended_item[crash-resume-complete-completed], tests/test_waits.py::test_an_item_ended_as_its_wait_came_due_stays_ended[complete-completed]

## REQ manual-cancellation-is-an-explicit-work-item-terminal-action

An operator MAY explicitly cancel a work item. The action SHALL require a
reason, stop active work, record an audit event, and prevent further chain
execution.
enforced-by: tests/api/test_terminal_actions.py::test_a_terminal_action_requires_a_reason[missing-cancel], tests/api/test_terminal_actions.py::test_a_terminal_action_ends_the_item_and_records_why[cancel], tests/api/test_terminal_actions.py::test_a_terminal_action_stops_active_work[cancel], tests/test_operator_surface.py::test_a_terminal_action_is_a_work_item_action_that_needs_a_reason[cancel], tests/api/test_terminal_actions.py::test_no_door_runs_an_ended_items_chain_again[approve-cancel], tests/api/test_terminal_actions.py::test_no_door_runs_an_ended_items_chain_again[reject-cancel], tests/api/test_terminal_actions.py::test_ending_an_item_closes_its_pending_gate[cancel], tests/executor/test_entry_paths.py::test_no_entry_into_the_walk_runs_an_ended_item[walk-cancel-abandoned], tests/executor/test_entry_paths.py::test_no_entry_into_the_walk_runs_an_ended_item[crash-resume-cancel-abandoned], tests/test_waits.py::test_an_item_ended_as_its_wait_came_due_stays_ended[cancel-abandoned]

## REQ manual-escalation-reuses-context-by-default

Manual escalation SHALL resume its previous escalation session by default so
the escalation agent retains the work item's prior context.
enforced-by: tests/test_escalate.py::test_dispatch_resumes_an_existing_thread, tests/test_escalate.py::test_a_resumed_escalation_keeps_its_original_runtime[resumed]

## REQ manual-escalation-may-start-fresh

An operator MAY request that a manual escalation start a new session instead
of resuming its prior one.
enforced-by: tests/test_escalate.py::test_dispatch_new_thread_starts_fresh_and_bumps_thread_number, tests/test_escalate.py::test_a_resumed_escalation_keeps_its_original_runtime[fresh]

## REQ exec-node-runs-then-advances

The executor SHALL run an execution node's task group or ordered steps and,
when they complete successfully, advance to the following ordered node.
enforced-by: tests/executor/test_walk.py::test_steps_are_ordered_while_tasks_inside_a_step_are_concurrent, tests/executor/test_walk.py::test_the_worktree_and_setup_command_are_prepared_without_an_env_node, tests/executor/test_walk.py::test_an_exec_node_that_completes_advances_to_the_next_exec_node

## REQ gate-node-opens-and-halts-execution

When the executor reaches a gate node, it SHALL open that gate and SHALL NOT
start the following node until the gate is approved.
enforced-by: tests/executor/test_gates.py::test_gate_node_halts_until_approved, tests/test_gates.py::test_walk_stops_at_first_gate

## REQ gate-approval-advances-to-next-node

When a gate is approved, the executor SHALL advance to the node after that
gate in the materialized chain.
enforced-by: tests/executor/test_gates.py::test_gate_approval_advances_to_the_node_after_the_gate, tests/executor/test_gates.py::test_a_walk_re_entered_at_an_approved_gate_passes_over_it, tests/executor/test_gates.py::test_a_resume_at_an_approved_gate_continues_past_it, tests/test_planning_chain.py::test_spec_gate_offers_the_document_then_reject_and_approve

## REQ gate-rejection-follows-gate-reject-target

When a gate is rejected, the executor SHALL apply that gate node's own
`reject_to` behaviour.
enforced-by: tests/executor/test_gates.py::test_gate_rejection_follows_its_own_reject_to, tests/executor/test_gates.py::test_a_rejection_with_no_reject_to_re_enters_the_execution_node_before_the_gate, tests/executor/test_gates.py::test_a_rejection_cannot_be_aimed_forward_past_the_gate, tests/executor/test_gates.py::test_a_fixed_verdict_re_enters_the_execution_node_before_the_gate, tests/api/test_gates.py::test_rejecting_the_final_gate_re_enters_at_implementation, tests/skills/test_gate_review.py::test_verdict_reenters_the_walk_at_the_right_node[reject-0], tests/test_planning_chain.py::test_spec_gate_offers_the_document_then_reject_and_approve
origin: src/kraft/executor/gates.py §reject_target -- a gate with no `reject_to` re-enters at the nearest preceding *execution* node, not at the gate itself. A V1 gate has no execution shape, so the old fallback dispatched nothing and re-requested the same gate, a ping-pong bounded only by the reject loop's cap; re-running the node that produced what the gate is about is what makes the Kraft-rv6i "measure the repair rather than trust it" rule hold at a gate. A gate with nothing before it falls back to itself, which is the one case where there is no work to re-measure.

## REQ a-rerun-back-before-an-approved-gate-asks-it-again

WHEN a gate's rejection, or a person's request for changes with no gate
pending, sends the chain back to a node at or before an already approved gate,
the system SHALL ask that gate again when the re-run reaches it, and SHALL pass
over it once it is approved again.
enforced-by: tests/executor/test_default_chain.py::test_a_final_review_rejection_asks_the_approved_local_review_again, tests/executor/test_walk_rewind.py::test_a_rewind_back_past_approved_gates_asks_each_again[one-gate], tests/executor/test_walk_rewind.py::test_a_rewind_back_past_approved_gates_asks_each_again[two-gates]
origin: src/kraft/store/gates.py §approval_stands -- the re-run is new work under the gate, and neither motion writes a `gate_reopened` for the gates it spans. The walk used to read only the newest gate event of any gate, which re-asked these by accident (a rewind past one approved gate, the newest, passed over it) and re-asked an older approved gate a clean restart should pass. A gate's approval is now read for that gate alone, and these two motions are read from their own events.

## REQ gate-decision-is-recorded-with-its-note

When a gate is approved or rejected, the system SHALL record a `gate_approved`
or `gate_rejected` event naming the gate. A rejection SHALL carry the
reviewer's note: one without a note SHALL be refused and SHALL leave the gate
open, and the note SHALL reach the node the rejection re-enters. The note of a
gate rejection, and of a gate's bounce on an unanswered must-fix, SHALL reach no
agent of a later node.
enforced-by: tests/executor/test_default_chain.py::test_a_rejection_note_reaches_only_the_node_it_re_enters[re-enters-a-node-with-no-agent], tests/executor/test_default_chain.py::test_a_rejection_note_reaches_only_the_node_it_re_enters[re-enters-a-node-with-an-agent], tests/executor/test_gates_feedback.py::test_a_bounce_note_reaches_no_agent_past_its_reject_target, tests/api/test_gates.py::test_a_gate_approval_is_recorded_naming_its_gate, tests/api/test_gates.py::test_gate_reject_requires_note_and_re_runs_the_producer, tests/test_gates.py::test_reject_records_the_note_and_reopen_flips_the_row, tests/test_planning_chain.py::test_spec_gate_offers_the_document_then_reject_and_approve, tests/test_planning_chain.py::test_a_rejected_plan_rerun_is_framed_as_a_revision, tests/skills/test_gate_review.py::test_verdict_reenters_the_walk_at_the_right_node[reject-0]
origin: src/kraft/api/routes/gates.py §reject_gate -- carried from the retired legacy gate spec (the former `docs/intent/gates.md`, deleted): its approve, reject-note and note-as-steer requirements describe behaviour V1 kept, in legacy vocabulary.

## REQ gate-rejection-is-bounded-by-its-reject-loop

Each rejection of a gate SHALL count against that gate's own reject loop. At
the loop's cap the system SHALL stop the work item for a human, naming the
loop, rather than re-run the rejected work.
enforced-by: tests/api/test_gates.py::test_gate_reject_is_bounded_by_its_reject_loop, tests/skills/test_gate_review.py::test_repeated_fixed_verdicts_breach_the_reject_loop
origin: src/kraft/executor/gates.py §reject_loop_key -- carried from the retired legacy gate spec's per-gate-name reject-loop requirements: V1 keys the loop by the gate node's own id, for every gate.

## REQ a-gate-reject-gives-the-rerun-its-fix-rounds-back

WHEN a gate rejection sends the work item back, the system SHALL reset the
fix-loop counter of every execution node from the re-entry node up to the
gate, whoever rejected, and SHALL record the counters it reset in a
`cap_counters_reset` event naming who rejected. It SHALL NOT reset any other
counter, nor reset anything when the rejection breached the gate's reject loop.
enforced-by: tests/executor/test_gates_reject_cap.py::test_a_rejection_gives_the_nodes_it_reruns_their_fix_rounds_back[human], tests/executor/test_gates_reject_cap.py::test_a_rejection_gives_the_nodes_it_reruns_their_fix_rounds_back[assistant], tests/executor/test_gates_reject_cap.py::test_a_rejection_gives_the_nodes_it_reruns_their_fix_rounds_back[agent], tests/executor/test_gates_reject_cap.py::test_a_rejection_gives_the_nodes_it_reruns_their_fix_rounds_back[kraft], tests/executor/test_gates_reject_cap.py::test_a_rejection_that_re_runs_nothing_resets_nothing
origin: src/kraft/store/counters.py §reset_fix_loops -- Kraft-9d8b2.150: a rejection left the counter where the pass before stopped, so `verification` re-entered at round 2 of 5 and measured new work on the rounds old work had left. Not a breach of `only-a-person-resets-a-cap-counter`: each rejection spends the gate's own reject loop, which only a person resets, so what an agent can run stays bounded.

## REQ each-pass-of-a-node-is-numbered

The work item detail SHALL say which pass of its node each session ran in, and
for a node that ran more than once what started each pass. A new pass SHALL
start at the first session after a gate rejection, a retry or a base-change
restart that re-runs the node, and where a measurement's round drops. A retry
of one step or task SHALL NOT start a pass of its own node unless it started
the node's rounds over.
enforced-by: tests/store/test_passes.py::test_a_nodes_sessions_are_numbered_by_the_pass_they_ran_in[reject-at-the-round-it-left-off], tests/store/test_passes.py::test_a_nodes_sessions_are_numbered_by_the_pass_they_ran_in[retry-of-one-task-is-another-attempt], tests/store/test_passes.py::test_a_nodes_sessions_are_numbered_by_the_pass_they_ran_in[a-persons-retry-of-one-task-starts-the-rounds-over], tests/store/test_passes.py::test_each_node_counts_its_own_passes, tests/api/test_scope_runs.py::test_detail_keeps_each_pass_of_a_node_under_its_own_number[rejected-back-at-the-round-it-left-off]
origin: src/kraft/store/passes.py §number_passes -- Kraft-9d8b2.150: only a drop in the round number was read as a new pass, so a re-run that resumed at the round it left off at was shown as one more attempt of that round, and the passes before the newest were not shown at all.

## REQ gate-control-does-not-generate-review-work

A gate node SHALL be a decision control point and SHALL NOT generate its own
review artifact. A preceding execution node SHALL generate any artifact a gate
uses.
enforced-by: tests/executor/test_gates.py::test_gate_node_halts_until_approved, tests/executor/test_gates.py::test_a_gate_shows_the_artifact_its_own_field_names

## REQ chain-finalized-remains-a-dedicated-marker

A gate with the dedicated `chain_finalized` marker SHALL retain Kraft's
chain-review behaviour; other gate nodes SHALL have ordinary pause and
approval behaviour.
enforced-by: tests/executor/test_gates.py::test_the_chain_finalized_marker_not_the_gate_name_selects_chain_review, tests/executor/test_gates.py::test_an_ordinary_gate_has_ordinary_pause_and_approval_behaviour, tests/templates/test_models.py::test_an_attachment_never_trims_the_chain_finalized_gate
origin: src/kraft/api/routes/gates.py §apply_approval -- the marker selects the final-review path, and what that path still does in V1 is refuse an approval whose review document was never written (every other gate is answerable with nothing to read). Splicing a reviewer's revised nodes back in at this gate is **not** part of V1: the parked legacy splice was deleted. Plan-driven revision came back as its own node and gate after the plan (Kraft-oydes, the `chain-revision-*` requirements below), and the final gate revises nothing.

## REQ chain-revision-changes-only-the-unexecuted-tail

WHEN a chain revision is applied, the system SHALL change only nodes after the
revision's own gate, and SHALL refuse the whole change set if it skips,
overrides or adds before a node at or before that gate.
enforced-by: tests/templates/test_revision.py::test_a_revision_changes_only_the_nodes_after_its_gate[skip-a-run-node], tests/templates/test_revision.py::test_a_revision_changes_only_the_nodes_after_its_gate[skip-its-own-gate], tests/templates/test_revision.py::test_a_revision_changes_only_the_nodes_after_its_gate[override-a-run-node], tests/templates/test_revision.py::test_a_revision_changes_only_the_nodes_after_its_gate[add-before-the-gate], tests/templates/test_revision.py::test_a_change_set_skips_adds_and_overrides_only_what_it_names
origin: src/kraft/templates/revision.py §revise -- Kraft-oydes: a change set, not a spliced tail, because the pre-V1 splice dropped what its reviewer did not re-emit (Kraft-eod0, Kraft-gnn1).

## REQ chain-revision-cannot-skip-a-gate

IF a chain revision skips or overrides a gate node, THEN the system SHALL refuse
the whole change set.
enforced-by: tests/templates/test_revision.py::test_a_revision_can_never_skip_or_change_a_gate[skip-a-gate], tests/templates/test_revision.py::test_a_revision_can_never_skip_or_change_a_gate[skip-the-final-gate], tests/templates/test_revision.py::test_a_revision_can_never_skip_or_change_a_gate[override-a-gate], tests/templates/test_revision.py::test_a_revision_can_never_skip_or_change_a_gate[override-the-final-gate], tests/templates/test_revision.py::test_a_change_set_that_would_not_validate_is_refused[add-a-gate]
origin: src/kraft/templates/revision.py §revise

## REQ chain-revision-cannot-remove-merge-request-work

IF a chain revision skips a node any of whose steps, recovery steps included,
run a forge task or write the merge request's description, THEN the system SHALL refuse the whole change set.
enforced-by: tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[describe_merge_request], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[draft_merge_request], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[merge_request_feedback], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[mark_ready], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[external_approval], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[merge], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_step_of_the_default_chains_merge_request[post_merge_ci], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_merge_request_node_of_any_chain[a-forge-action], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_merge_request_node_of_any_chain[a-forge-wait], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_merge_request_node_of_any_chain[the-mr-description], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_node_whose_only_merge_request_work_is_its_recovery[node-on-failure], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_node_whose_only_merge_request_work_is_its_recovery[fix-loop], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_node_whose_only_merge_request_work_is_its_recovery[on-conflict], tests/templates/test_revision.py::test_a_revision_cannot_skip_a_node_whose_only_merge_request_work_is_its_recovery[task-on-failure]
origin: src/kraft/templates/revision.py §_lands -- Kraft-eh5as: without it a revision could skip every node that lands the change, and the item would complete with nothing merged. Kraft-8cu5r: recovery steps count too.

## REQ chain-revision-approval-applies-what-was-shown

IF an approval of a chain revision -- a person's or a reviewing agent's --
carries a digest other than that of the revision it would apply, THEN the
system SHALL refuse the approval as a conflict and SHALL apply nothing. A
person's approval with no digest at all SHALL be refused the same way. An
agent's own review SHALL capture its digest immediately before it dispatches
its reviewer, and its approval SHALL be checked against that digest rather
than against whatever a person separately rendered.
enforced-by: tests/api/test_chain_revision_gate.py::test_an_approval_applies_what_its_approver_saw_not_a_later_render, tests/api/test_chain_revision_gate.py::test_a_revision_approval_that_carries_no_digest_is_refused, tests/executor/test_gates_autoreview.py::test_agent_approval_refuses_an_artifact_edited_after_its_read, tests/executor/test_gates_autoreview.py::test_agent_approval_refuses_even_when_a_person_renders_the_new_version, tests/executor/test_gates_autoreview.py::test_agent_approval_of_an_unedited_artifact_still_applies
origin: src/kraft/api/routes/gates.py §_revise -- Kraft-ze1yj, Kraft-ec66w: the digest is the approver's own, echoed from the artifact they read, not the gate's last render. The agent path's own digest is `kraft.executor.gates._chain_revision_seen` (Kraft-rndd1), captured via `LaunchContext.chain_revision_digest` (`revision.artifact_digest` bound to `st.library` in `deps.launch`) and threaded into `apply_approval` as its existing `seen` keyword, which now only falls back to `store.shown_revision` when the caller supplied none.

## REQ invalid-chain-revision-never-reaches-the-chain

IF an approved chain revision cannot be read, or its revised chain does not
validate under the model and policy intake uses, THEN the system SHALL refuse the
approval with the reason and SHALL leave the item's chain unchanged.
enforced-by: tests/executor/test_chain_revision.py::test_an_invalid_revision_never_reaches_the_chain, tests/templates/test_revision.py::test_anything_but_one_strict_change_set_is_refused[unknown-key], tests/templates/test_revision.py::test_a_change_set_that_would_not_validate_is_refused[skip-a-reject-target], tests/templates/test_revision.py::test_a_change_set_that_would_not_validate_is_refused[add-a-merge-before-the-final-gate], tests/templates/test_revision.py::test_a_change_set_that_would_not_validate_is_refused[cap-above-its-parent], tests/templates/test_revision.py::test_an_override_stays_within_the_administrator_maxima[attempts], tests/templates/test_revision.py::test_an_added_node_stays_within_the_administrator_maxima, tests/templates/test_revision.py::test_the_gate_says_why_a_proposal_cannot_be_approved[unreadable], tests/templates/test_revision.py::test_the_gate_says_why_a_proposal_cannot_be_approved[unappliable]
origin: src/kraft/api/routes/gates.py §_revise

## REQ unchanged-chain-revision-advances-without-a-human

WHEN a chain revision proposes no change, the system SHALL pass its gate without
requesting a human decision and SHALL record the proposal's rationale in an
event.
enforced-by: tests/executor/test_chain_revision.py::test_an_unchanged_revision_advances_without_a_human, tests/executor/test_chain_revision.py::test_a_proposed_change_stops_at_the_gate, tests/executor/test_chain_revision.py::test_a_malformed_revision_is_never_read_as_no_change[prose], tests/executor/test_chain_revision.py::test_a_malformed_revision_is_never_read_as_no_change[truncated-json], tests/executor/test_chain_revision.py::test_a_malformed_revision_is_never_read_as_no_change[unknown-key], tests/executor/test_chain_revision.py::test_a_malformed_revision_is_never_read_as_no_change[empty]
origin: src/kraft/executor/gates.py §maybe_gate

## REQ revised-chain-is-what-every-later-reader-sees

WHEN a chain revision is approved, the system SHALL replace the chain the item
runs with the revised chain, in one transaction with a `chain_revised` event
carrying the change set and its diff, and every later walk, resume, retry fork
and chain view SHALL read the revised chain. A chain revised while a walk runs
(an applied item draft) SHALL take effect at that walk's next node boundary,
never inside the node running, with the walk's place found by node id; IF the
node before that place is no longer where the walk left it, THEN the system
SHALL stop the item for a person rather than continue.
enforced-by: tests/executor/test_walk_revised.py::test_a_running_walk_runs_the_nodes_a_revision_changed_after_it, tests/executor/test_walk_revised.py::test_the_node_running_keeps_the_steps_it_started_with, tests/executor/test_walk_revised.py::test_a_walk_whose_place_left_the_chain_stops_for_a_person[gone], tests/executor/test_walk_revised.py::test_a_walk_whose_place_left_the_chain_stops_for_a_person[moved], tests/executor/test_chain_revision.py::test_an_approved_revision_is_the_chain_every_later_reader_sees, tests/executor/test_chain_revision.py::test_a_resume_after_an_approved_revision_runs_the_revised_chain, tests/executor/test_chain_revision.py::test_a_retry_after_a_revision_keeps_it, tests/executor/test_chain_revision.py::test_a_revision_after_a_retry_revises_the_forks_chain, tests/executor/test_chain_revision.py::test_approving_a_revision_twice_applies_it_once
origin: src/kraft/store/chain.py §revise_chain; the walk's re-read is src/kraft/executor/walk.py §run_once (UX V2 W9 G).

## REQ gate-auto-review-is-explicit-and-bounded

A gate node MAY declare an automated review task that reports a verdict on the
gate's decision. The system SHALL run it only with work-item opt-in and within
its effective delay and attempt limits. Such a task SHALL report a verdict for
the system to apply and SHALL NOT itself approve or reject the gate.

This is distinct from two neighbouring behaviours it is easy to conflate.
`gate-control-does-not-generate-review-work` forbids a gate *producing the
artifact* it shows, which a verdict-reporting reviewer does not do — it reads an
artifact an earlier execution node produced.
`automated-review-is-an-explicit-optional-task` is a chain-level task that waits
on the *forge's* merge-request review, which is a different subject entirely.
enforced-by: tests/executor/test_gates.py::test_auto_review_runs_only_with_work_item_opt_in, tests/executor/test_gates.py::test_auto_review_waits_out_its_effective_delay, tests/executor/test_gates.py::test_auto_review_stops_at_its_effective_attempt_limit, tests/executor/test_gates.py::test_auto_review_reports_a_verdict_and_cannot_clear_its_own_gate, tests/executor/test_gates.py::test_a_node_override_permits_or_suppresses_the_declared_auto_review, tests/executor/test_gates.py::test_an_override_cannot_switch_on_a_gate_that_declares_no_auto_review, tests/executor/test_gates.py::test_a_gate_cannot_declare_a_reviewer_that_cannot_report_a_verdict, tests/executor/test_gates.py::test_an_unpaired_skip_counts_as_its_own_attempt, tests/executor/test_gates.py::test_an_override_that_cannot_do_anything_is_refused_at_the_door
origin: src/kraft/templates/models.py §GateNode -- "declare" is one field, `auto_review: AnyTask | None`, not a boolean plus a name: a bare `auto_escalate: true` could only mean "Kraft's own default reviewer", which is the name indirection V1 deletes. "Effective" is policy vocabulary and stays policy-owned -- the delay is `policy.auto_escalate_delay_s` folded through `store.effective_auto_escalate_delay_s`, the attempt bound is `policy.auto_review_attempts` -- so neither is duplicated onto the node. The per-item override keeps its persisted, publicly exposed key name `auto_escalate` (`db.py`'s `work_items.node_overrides`, `set_node_overrides`) and can only *suppress*: it names no task, so it cannot arm a gate that declares none. "SHALL NOT itself approve or reject" is enforced by dispatching the reviewer as a worker (`run_agent_task`'s `identify_as_worker` default, which sets `KRAFT_WORK_ITEM_ID` and therefore `client.context._forbid_self_action`); the pinned test asserts nothing overrides that default rather than re-testing the client guard.

## REQ checks-first-reviewer-never-clears-a-gate

A gate whose `auto_review_mode` is `checks_first` SHALL NOT be approved by its
reviewer's verdict, whatever that verdict is.
enforced-by: tests/test_gate_review.py::test_checks_first_never_clears_the_gate[approve], tests/test_gate_review.py::test_checks_first_never_clears_the_gate[pass], tests/test_gate_review.py::test_checks_first_never_clears_the_gate[fixed], tests/test_gate_review.py::test_checks_first_never_clears_the_gate[reject], tests/test_gate_review.py::test_checks_first_verdict_resolution[approve-is-pass]
origin: src/kraft/executor/gates.py §review_gates -- `gate_review.review` maps the verdict, and `review_gates` applies its own allowlist to whatever came back (`approve` is `pass`, anything but `reject`, `pass` and `undecided` is `undecided`) and handles `pass` before the claim, where every other verdict would reach `apply_rejection`.

## REQ gate-auto-review-refuses-a-profiles-fallback-list

`fallback-entry-is-validated` already refuses, at template load, a gate's
review task that declares its own fallback list, because the review runs
once and never walks it. It cannot refuse one supplied by the task's
`profile:` the same way, because a profile's list is read live from
`harnesses.yaml`, not at template load: a chain that validated clean today
can select a profile whose list grows one tomorrow. The system SHALL instead
refuse it at the review's own launch, naming the gate and the profile, and
SHALL leave the gate pending for a human rather than run the reviewer.
enforced-by: tests/executor/test_gates_autoreview.py::test_auto_review_refuses_a_profiles_own_fallback_list
origin: src/kraft/gate_review.py §_profile_fallback_refusal (Kraft-t4y8g) -- reuses `executor/fallback.py` §fallback_list, the same lookup `dispatch.dispatch_node`'s own loop makes; checked at launch rather than template lint or `kraft admin doctor` because both of those would read `harnesses.yaml` once and could go stale the moment an operator edits a profile afterward.

## REQ attachment-behaviour-is-explicit-gate-configuration

Spec and plan attachment behaviour SHALL be configured explicitly on their
gate nodes and SHALL NOT be inferred from a preceding execution node.
enforced-by: tests/templates/test_models.py::test_an_attachment_drops_the_gate_that_decides_it_and_its_producing_node, tests/templates/test_models.py::test_an_attachment_does_not_drop_a_gate_no_attachment_kind_names, tests/templates/test_library.py::test_lint_refuses_a_node_mixing_tasks_with_and_without_produces, tests/templates/test_library.py::test_lint_refuses_a_node_whose_tasks_produce_two_different_kinds
origin: src/kraft/templates/models.py §trim_for_attachments -- both ends are declared: the gate's own `artifact:` and the producing node's tasks' `produces:`. The kind-to-gate-*name* table this replaces (`templates.ATTACHMENT_GATES`) is deleted. The producing node is dropped as well as the gate, which legacy got for free by having them be one node. Intake reaches it through `ResolvedChain.materialize(attachment_kinds=...)` (`api/routes/work_items.py`, `executor/entry.py`), which is the path the model pins exercise; `trim_for_attachments` is a wrapper with no `src/` caller.

## REQ task-recovery-retries-only-the-task

When a task-level recovery succeeds, the system SHALL retry only the failed
task.
enforced-by: tests/executor/test_recovery.py::test_a_task_recovery_retries_only_the_failed_task, tests/executor/test_recovery.py::test_a_task_recovery_is_told_the_failure_it_repairs

## REQ step-recovery-retries-the-entire-step

When a step-level recovery succeeds, the system SHALL retry every task in the
failed concurrent step and SHALL NOT rerun preceding successful steps.
enforced-by: tests/executor/test_recovery.py::test_a_step_recovery_reruns_every_task_in_the_step_and_no_earlier_step, tests/executor/test_recovery.py::test_a_step_handler_reruns_a_task_its_own_handler_already_recovered

## REQ node-recovery-retries-the-entire-node

When an execution-node recovery succeeds, the system SHALL retry that node
from its first step.
enforced-by: tests/executor/test_recovery.py::test_a_node_recovery_reruns_the_node_from_its_first_step[no-fix-loop], tests/executor/test_recovery.py::test_a_node_recovery_reruns_the_node_from_its_first_step[clean-is-recorded], tests/executor/test_recovery.py::test_a_node_recovery_reruns_the_node_from_its_first_step[findings-enter-the-fix-loop], tests/executor/test_recovery.py::test_a_node_recovery_reruns_the_node_from_its_first_step[findings-enter-an-early-fix-loop]

## REQ parallel-step-settles-before-recovery

When one task in a concurrent step fails, the system SHALL allow already
started sibling tasks to settle and SHALL NOT start a later step before
recovery begins.
enforced-by: tests/executor/test_recovery.py::test_a_concurrent_step_settles_before_recovery_begins, tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[paused-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[paused-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[paused-node], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[budget-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[budget-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[budget-node], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[rate_limited-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[rate_limited-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[rate_limited-node], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[config_error-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[config_error-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[config_error-node], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[waiting-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[waiting-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[waiting-node], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[infra_stop-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[infra_stop-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[infra_stop-node], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[base_moved-task], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[base_moved-step], tests/executor/test_recovery.py::test_no_recovery_launches_while_a_sibling_in_the_step_stopped[base_moved-node], tests/executor/test_recovery.py::test_a_measure_without_a_spent_set_runs_no_handler

## REQ recovery-plan-supports-task-groups-or-steps

A recovery plan SHALL define exactly one of a concurrent task group or ordered
steps and SHALL NOT contain gates, nested recovery handlers, or a fix loop.
enforced-by: tests/templates/test_failure_controls.py::test_a_handler_cannot_nest_inside_another_control[recovery-task], tests/templates/test_failure_controls.py::test_a_handler_cannot_nest_inside_another_control[recovery-step], tests/templates/test_failure_controls.py::test_a_handler_cannot_nest_inside_another_control[fix-loop-task], tests/templates/test_failure_controls.py::test_a_handler_cannot_nest_inside_another_control[judge], tests/templates/test_failure_controls.py::test_a_handler_cannot_nest_inside_another_control[escalation], tests/templates/test_failure_controls.py::test_a_handler_cannot_nest_inside_another_control[on-conflict], tests/templates/test_failure_controls.py::test_a_recovery_plan_is_one_shape_with_no_gate_or_fix_loop, tests/templates/test_models.py::test_recovery_plan_and_fix_loop_also_require_one_execution_shape

## REQ nearest-recovery-handler-wins

For a task failure, the system SHALL select at most one recovery handler, in
task, step, then execution-node precedence order.
enforced-by: tests/executor/test_recovery.py::test_the_nearest_handler_wins_and_only_it_runs[task-wins], tests/executor/test_recovery.py::test_the_nearest_handler_wins_and_only_it_runs[step-wins], tests/executor/test_recovery.py::test_the_nearest_handler_wins_and_only_it_runs[node-only], tests/executor/test_recovery.py::test_a_stop_or_a_question_spends_no_recovery[paused], tests/executor/test_recovery.py::test_a_stop_or_a_question_spends_no_recovery[budget], tests/executor/test_recovery.py::test_a_stop_or_a_question_spends_no_recovery[rate_limited], tests/executor/test_recovery.py::test_a_stop_or_a_question_spends_no_recovery[needs_context]

## REQ recovery-tasks-run-after-a-concurrent-step-settles

When several failed tasks in one concurrent step have task-level recovery
handlers, the system SHALL run those recovery handlers only after that step has
settled and SHALL run them sequentially.
enforced-by: tests/executor/test_recovery.py::test_sibling_task_recoveries_run_one_at_a_time_after_the_step_settles

## REQ failed-recovery-enters-node-fix-loop-or-needs-human

When a selected recovery handler does not restore its scope, the system SHALL
enter the declaring execution node's fix loop when one exists, or otherwise
stop for a human.
enforced-by: tests/executor/test_recovery.py::test_a_recovery_that_does_not_take_enters_the_fix_loop_or_stops[fix-loop], tests/executor/test_recovery.py::test_a_recovery_that_does_not_take_enters_the_fix_loop_or_stops[no-fix-loop]

## REQ a-repair-with-concerns-stops-for-a-human

When a task, step or execution-node recovery handler finishes
`done_with_concerns`, the system SHALL stop for a human with the handler's
concerns as the reason and SHALL NOT measure the recovered scope again. The
exception is an execution-node recovery in a node with a fix loop: the system
SHALL hand the node's failure and the handler's concerns to the fix loop, whose
judge, where the node has one, SHALL rule before the first fix cycle, and
`stop_needs_human` stops the item before any cycle is spent. In a node without a
fix loop that stop is a stuck stop, which the node's declared escalation or
automatic escalation may answer.
enforced-by: tests/executor/test_recovery.py::test_a_repair_with_concerns_stops_for_a_human_rather_than_re_measuring[task], tests/executor/test_recovery.py::test_a_repair_with_concerns_stops_for_a_human_rather_than_re_measuring[step], tests/executor/test_recovery.py::test_a_repair_with_concerns_stops_for_a_human_rather_than_re_measuring[node], tests/executor/test_recovery.py::test_a_doubted_repair_in_a_fix_loop_node_is_judged_then_fixed, tests/executor/test_recovery.py::test_a_judge_stops_a_doubted_repair_before_any_fix, tests/executor/test_recovery.py::test_a_doubted_repair_in_a_judgeless_fix_loop_node_still_fixes, tests/executor/test_stuck_escalation.py::test_a_stuck_stop_is_escalated_by_exactly_one_mechanism[doubted repair without a fix loop-declared], tests/executor/test_stuck_escalation.py::test_a_stuck_stop_is_escalated_by_exactly_one_mechanism[doubted repair without a fix loop-undeclared], tests/executor/test_base_change.py::test_a_conflict_handler_s_concerns_do_not_stop_its_resolved_rebase
origin: src/kraft/executor/dispatch.py §run_recovery -- for an ordinary task doubts are information for the next gate (`_ADVANCING`); for a repair they are a verdict on whether repair was possible at all (Kraft-s7c04.56, b5afe84c). A conflict handler is excluded: its `done_with_concerns` means "resolved, but upstream touches this item" and rides `CONFLICT_RESOLVED` into the span's reopened gates.

## REQ fix-loop-is-an-exec-node-control

A fix loop SHALL be configured only on an execution node and SHALL name its
fixing tasks explicitly.
enforced-by: tests/templates/test_failure_controls.py::test_a_fix_loop_is_an_execution_node_control_naming_its_fixing_tasks

## REQ fix-loop-supports-one-ordered-repair-shape

A fix loop SHALL define exactly one concurrent task group or ordered steps.
enforced-by: tests/templates/test_models.py::test_recovery_plan_and_fix_loop_also_require_one_execution_shape, tests/templates/test_models.py::test_a_fix_loop_tasks_group_resolves_to_a_main_step_under_its_container, tests/executor/test_fix_loop_outcomes.py::test_a_failed_sync_step_stops_naming_it_without_spending_an_attempt

## REQ fix-loop-remeasures-the-whole-node

After each successful fix-loop attempt, the system SHALL rerun the execution
node from its first step before deciding whether another attempt is needed.
WHEN the fix loop doesn't start on a measurement that ended early, the system
SHALL instead continue it with the steps that didn't run.
enforced-by: tests/executor/test_walk.py::test_a_fix_loop_attempt_remeasures_the_node_from_its_first_step, tests/executor/test_walk_early.py::test_a_declined_early_start_continues_and_amends_its_record[ci-at-once]

## REQ fix-loop-is-bounded-and-detects-stall

A fix loop SHALL enforce its effective attempt and duration limits and SHALL
stop for a human when the loop is exhausted or detects that it is not making
progress. A fix-loop repair round that changes none of the checkout, a review
thread or the merge request description SHALL stop the loop for a human without
measuring the node again. A finding the measurement did not re-read SHALL
neither extend nor reset its stall count, and the whole-set check SHALL NOT
compare a measurement with a previous one that read other tasks. A reply round's
record SHALL follow no fix: it extends no stall count and no regression is read across it.
enforced-by: tests/test_fix_loop.py::test_fix_loop_cap_breach, tests/test_fix_loop.py::test_fix_loop_wall_clock_breach, tests/test_fix_loop_memory.py::test_a_reworded_repeat_is_recognised_as_the_same_finding, tests/skills/test_fix_loop_judge.py::test_stuck_fingerprint_found_once_it_survives_enough_fixes, tests/executor/test_seeded_failure_walk.py::test_a_failing_item_walks_recovery_then_the_fix_loop_then_escalation, tests/executor/test_fix_loop_outcomes.py::test_a_repair_that_never_ran_spends_no_attempt_and_names_its_own_cause[rate_limited-rate_limited-rate_limited], tests/executor/test_fix_loop_outcomes.py::test_a_repair_that_never_ran_spends_no_attempt_and_names_its_own_cause[waiting-waiting-waiting], tests/executor/test_fix_loop_outcomes.py::test_a_repair_that_never_ran_spends_no_attempt_and_names_its_own_cause[infra_stop-needs_human-needs_human], tests/executor/test_fix_loop_outcomes.py::test_a_repair_that_never_ran_spends_no_attempt_and_names_its_own_cause[config_error-needs_human-needs_human], tests/executor/test_fix_loop_outcomes.py::test_a_repair_that_never_ran_spends_no_attempt_and_names_its_own_cause[paused-paused-active], tests/executor/test_fix_loop_outcomes.py::test_a_repair_that_ran_and_failed_is_a_spent_attempt, tests/executor/test_fix_loop_outcomes.py::test_a_refunded_cycle_does_not_read_as_no_progress_on_re_entry, tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_nothing_stops_without_measuring_again[done], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_nothing_stops_without_measuring_again[failed], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_nothing_stops_without_measuring_again[with-concerns], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_nothing_stops_without_measuring_again[after-an-earlier-thread-update], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_anything_measures_again[uncommitted-edit], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_anything_measures_again[thread-reply], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_anything_measures_again[snapshot-refused], tests/executor/test_fix_loop_outcomes.py::test_a_fix_round_that_changed_anything_measures_again[mr-meta-edit], tests/executor/test_measurement.py::test_an_unmeasured_finding_holds_its_stuck_streak[held-not-reset], tests/executor/test_walk_early.py::test_the_whole_set_stuck_check_needs_the_same_tasks_read[previous-read-other-tasks]

## REQ findings-measured-lists-the-tasks-with-a-session

WHEN the system records `findings_measured`, the event SHALL list the node's
measuring tasks that have a session at that round and those that have none.
enforced-by: tests/test_findings_loop.py::test_findings_measured_lists_the_tasks_with_a_session_and_those_without, tests/executor/test_reply_round_rules.py::test_a_reply_round_record_pairs_no_fix[marked-pairs-none], tests/executor/test_reply_round_rules.py::test_a_reply_round_record_pairs_no_fix[stuck-fingerprint-ignores-the-marked-record], tests/executor/test_reply_round_rules.py::test_a_reply_round_record_pairs_no_fix[regressed-ignores-the-marked-record]
origin: src/kraft/executor/walk.py

## REQ a-step-that-did-not-run-contributes-nothing

WHEN a node is measured and an earlier step's latest result did not advance,
the system SHALL NOT read a later step's result recorded before it. For a node
whose fix loop starts early, the system SHALL read no step past the one the
measurement reached, whatever an earlier step recorded.
enforced-by: tests/executor/test_scopes.py::test_collect_findings_reads_a_later_step_only_if_no_earlier_step_stopped_after_it[stale], tests/executor/test_measurement.py::test_a_later_steps_question_is_asked_only_if_no_earlier_step_stopped_after_it[earlier-step-stopped-after-it], tests/executor/test_measurement.py::test_a_measurement_reads_only_the_steps_it_reached[early-reads-the-steps-it-reached]
origin: src/kraft/executor/dispatch.py

## REQ a-resumed-measurement-reads-its-own-rows

WHEN a node's fix loop starts early and a measurement of the node is resumed
after a park, a crash or a resume, the system SHALL continue it at its own round
and SHALL read as its result only the steps it has reached, its reused and
preserved sessions included.
enforced-by: tests/executor/test_walk_early.py::test_a_parked_re_measure_resumes_at_its_own_round[own-round], tests/executor/test_walk_early.py::test_a_parked_re_measure_resumes_at_its_own_round[after-a-restart], tests/executor/test_measurement.py::test_a_measurement_reads_only_the_steps_it_reached[early-reads-the-steps-it-reached]
origin: src/kraft/executor/walk.py

## REQ fix-cycle-started-carries-the-attempt-cap

WHEN a fix loop starts an attempt, the `fix_cycle_started` event SHALL carry
the loop's attempt cap.
enforced-by: tests/executor/test_default_chain.py::test_a_verification_failure_reruns_the_tests_and_review_not_the_implementer[tests-red], tests/executor/test_default_chain.py::test_a_verification_failure_reruns_the_tests_and_review_not_the_implementer[review-red]
origin: src/kraft/executor/walk.py

## REQ fix-loop-judge-is-optional

A fix loop MAY declare a judge. Without a judge, the system SHALL repeat
measurement and fixing until the node is clean or the loop reaches another
stopping condition.
enforced-by: tests/test_fix_loop.py::test_fix_loop_succeeds_first_cycle, tests/skills/test_fix_loop_judge.py::test_judge_verdict_fails_open_when_the_hook_is_not_registered

## REQ fix-loop-judge-runs-after-the-first-attempt

When configured, a fix-loop judge SHALL assess a measured result only after at
least one fixing attempt has run.
enforced-by: tests/skills/test_fix_loop_judge.py::test_round_one_fixes_freely_no_judge_call, tests/skills/test_fix_loop_judge.py::test_retry_fixes_freely_no_judge_call_on_the_first_post_retry_cycle

## REQ fix-loop-judge-has-three-decisions

A fix-loop judge SHALL decide whether to continue fixing, accept a clean
execution result, or stop for a human. A `stop_downgrade` on a measurement that
ended early SHALL continue that measurement rather than complete the node.
enforced-by: tests/executor/test_walk_early.py::test_a_declined_early_start_continues_and_amends_its_record[ci-at-once], tests/skills/test_fix_loop_judge.py::test_judge_continue_behaves_like_no_judge_present, tests/skills/test_fix_loop_judge.py::test_judge_stop_needs_human_preempts_the_cap, tests/skills/test_fix_loop_judge.py::test_judge_stop_downgrade_exits_the_loop_clean, tests/skills/test_fix_loop_judge.py::test_judge_stop_downgrade_does_not_downgrade_a_failing_task, tests/executor/test_agent_inputs.py::test_the_seeded_fix_loop_judge_declares_the_package_and_its_method

## REQ fix-loop-judge-cannot-override-limits

A fix-loop judge SHALL NOT cause the system to exceed the loop's effective
attempt or duration limits.
enforced-by: tests/skills/test_fix_loop_judge.py::test_judge_continue_behaves_like_no_judge_present

## REQ fix-loop-may-start-early

A node's fix loop MAY set `early`, which is off by default. A node without a
fix loop, and a recovery plan, SHALL NOT set it.

WHEN it does, and a step of the node's own steps finishes with every task
advanced and at least one finding at the loop severities that the fix loop
hasn't declined on the current commit, the system SHALL end the measurement
there without running the later steps, and SHALL hand the findings to the fix
loop without running the node's `on_failure`. Every outcome that outranks a
failed task SHALL outrank ending early.
enforced-by: tests/templates/test_failure_controls.py::test_early_is_a_flag_of_the_fix_loop_only[off-by-default], tests/templates/test_failure_controls.py::test_early_is_a_flag_of_the_fix_loop_only[on], tests/templates/test_failure_controls.py::test_early_is_a_flag_of_the_fix_loop_only[a-bool-only], tests/templates/test_failure_controls.py::test_early_is_a_flag_of_the_fix_loop_only[not-on-the-node], tests/templates/test_failure_controls.py::test_early_is_a_flag_of_the_fix_loop_only[not-on-a-recovery-plan], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[ends-early], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[early-off], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[below-the-loop-severities], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[a-failed-co-task-keeps-failed], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[a-pause-outranks-it], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[a-rate-limit-outranks-it], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[declined-on-this-commit], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[declined-on-another-commit], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[in-the-last-step], tests/executor/test_walk_early.py::test_an_early_end_goes_straight_to_the_fix_loop[measured-first], tests/executor/test_walk_early.py::test_an_early_end_goes_straight_to_the_fix_loop[after-on_failure]
origin: src/kraft/executor/dispatch.py

## REQ a-declined-early-start-is-saved-for-the-commit

WHEN the fix loop doesn't start on a measurement that ended early, the system
SHALL record that outcome for the commit in the judge's verdict event. Every
later measurement of that commit in the node's run, the re-measure after
`on_failure` included, SHALL NOT end early on those findings, collect them,
hand them to the fix loop or ask the judge about them again. A reply round SHALL
honour every `stop_downgrade` verdict on its commit, ended early or not, on every
node shape.
enforced-by: tests/executor/test_walk_early.py::test_a_declined_early_start_is_not_judged_again_on_the_same_commit[re-measure-passes], tests/executor/test_walk_early.py::test_a_declined_early_start_is_not_judged_again_on_the_same_commit[re-measure-fails], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[declined-on-this-commit], tests/executor/test_measurement.py::test_eligible_findings_end_a_measurement_early[declined-on-another-commit], tests/executor/test_reply_round_rules.py::test_a_reply_round_does_not_collect_what_the_judge_declined_on_the_head[loop-early], tests/executor/test_reply_round_rules.py::test_a_reply_round_does_not_collect_what_the_judge_declined_on_the_head[no-early]
origin: src/kraft/executor/walk.py

## REQ a-declined-early-start-continues-the-measurement

WHEN the fix loop doesn't start on a measurement that ended early, the system
SHALL run only the node's steps that didn't run, at the same round, SHALL amend
that measurement's one `findings_measured` event with their results instead of
recording another, and SHALL complete the node only when they pass. A
measurement whose record is written is over: a later entry SHALL start a new one.
enforced-by: tests/executor/test_walk_early.py::test_a_declined_early_start_continues_and_amends_its_record[ci-at-once], tests/executor/test_walk_early.py::test_a_declined_early_start_continues_and_amends_its_record[ci-parks-first], tests/executor/test_walk_early.py::test_a_recorded_measurement_is_not_resumed
origin: src/kraft/executor/walk.py

## REQ unmeasured-findings-hold-their-place

WHEN a measurement ends early, the system SHALL record the last findings of the
measuring tasks it did not run apart from its findings, as unmeasured findings.
A finding's measuring task SHALL be the session it was read from, never its
`source_plugin`. They SHALL never be eligible or in the list to fix. They SHALL
appear in the judge's and the repair's history marked as not re-read that round.
They SHALL keep their identities and severities, hold their stall count, gain no
REPEAT tag, and never read as fixed, regressed or stuck.
enforced-by: tests/executor/test_walk_early.py::test_findings_an_early_end_did_not_re_read_are_kept_apart, tests/executor/test_measurement.py::test_unmeasured_findings_are_the_last_findings_of_the_tasks_not_read[by-the-session-that-read-it], tests/executor/test_measurement.py::test_unmeasured_findings_are_the_last_findings_of_the_tasks_not_read[a-blind-failure], tests/executor/test_measurement.py::test_unmeasured_findings_are_the_last_findings_of_the_tasks_not_read[read-by-another-task], tests/executor/test_measurement.py::test_an_unmeasured_finding_holds_its_stuck_streak[held-not-extended], tests/executor/test_measurement.py::test_an_unmeasured_finding_holds_its_stuck_streak[never-stuck-while-unread], tests/executor/test_measurement.py::test_regressed_fingerprints_finds_a_finding_a_fix_undid[a-gap-where-it-was-not-re-read], tests/executor/test_round_prompts.py::test_the_history_marks_a_finding_nobody_re_read
origin: src/kraft/executor/dispatch.py

## REQ invalid-judge-result-does-not-block-the-loop

When a fix-loop judge cannot provide a valid decision, the system SHALL
continue under the loop's ordinary limits and stall detection.
enforced-by: tests/skills/test_fix_loop_judge.py::test_judge_result_resolution[done-STOP EVERYTHING-continue], tests/skills/test_fix_loop_judge.py::test_judge_result_resolution[done-None-continue], tests/skills/test_fix_loop_judge.py::test_judge_result_resolution[failed-stop_needs_human-continue], tests/skills/test_fix_loop_judge.py::test_judge_result_resolution[needs_context-continue-continue], tests/skills/test_fix_loop_judge.py::test_judge_dispatch_failure_falls_open_to_continue

## REQ stuck-escalation-is-an-exec-node-control

An execution node MAY declare a bounded escalation task that runs only after
its recovery and fix-loop controls cannot advance the node.
enforced-by: tests/executor/test_stuck_escalation.py::test_escalation_runs_only_after_recovery_and_the_fix_loop_and_retries_the_node, tests/executor/test_stuck_escalation.py::test_escalation_is_bounded_per_node, tests/executor/test_stuck_escalation.py::test_a_stop_the_controls_did_not_reach_is_not_escalated[needs_context], tests/executor/test_stuck_escalation.py::test_a_stop_the_controls_did_not_reach_is_not_escalated[config_error], tests/executor/test_stuck_escalation.py::test_a_stuck_stop_is_escalated_by_exactly_one_mechanism[stall-declared], tests/executor/test_stuck_escalation.py::test_a_stuck_stop_is_escalated_by_exactly_one_mechanism[judge stop_needs_human-declared], tests/executor/test_stuck_escalation.py::test_a_stop_outside_the_stuck_set_goes_straight_to_a_human[infra stop-declared], tests/executor/test_stuck_escalation.py::test_a_stop_outside_the_stuck_set_goes_straight_to_a_human[budget-declared]

## REQ successful-stuck-escalation-retries-the-node

When a stuck escalation succeeds, the system SHALL retry that execution node
from its first step.
enforced-by: tests/executor/test_stuck_escalation.py::test_escalation_runs_only_after_recovery_and_the_fix_loop_and_retries_the_node

## REQ failed-or-questioning-stuck-escalation-needs-human

When a stuck escalation fails or asks a question, the system SHALL leave the
work item for a human.
enforced-by: tests/executor/test_stuck_escalation.py::test_a_failed_or_questioning_escalation_leaves_the_item_for_a_human[failed], tests/executor/test_stuck_escalation.py::test_a_failed_or_questioning_escalation_leaves_the_item_for_a_human[needs_context], tests/executor/test_stuck_escalation.py::test_the_generic_auto_escalation_does_not_follow_a_declared_one

## REQ base-change-restarts-a-declared-chain-span

An execution node MAY declare `on_base_changed.restart_from` to restart the
chain at an earlier execution node when its work changes the worktree base.
enforced-by: tests/executor/test_base_change.py::test_a_moved_base_restarts_the_declared_span_and_spends_no_attempt, tests/executor/test_base_change.py::test_a_base_moved_stop_skips_the_nodes_later_steps_until_the_restart[loopless], tests/executor/test_base_change.py::test_a_base_moved_stop_skips_the_nodes_later_steps_until_the_restart[fix-loop], tests/executor/test_base_change.py::test_no_movement_and_no_declaration_mean_no_restart, tests/executor/test_base_change.py::test_restarts_are_bounded_by_the_nodes_own_counter[its-own-key], tests/executor/test_base_change.py::test_restarts_are_bounded_by_the_nodes_own_counter[the-policy-default]

## REQ base-change-is-not-an-execution-failure

When `on_base_changed` applies, the system SHALL restart the declared chain
span without spending a recovery attempt or fix-loop attempt on that base
change.
enforced-by: tests/executor/test_base_change.py::test_a_moved_base_restarts_the_declared_span_and_spends_no_attempt, tests/executor/test_base_change.py::test_a_base_moved_stop_skips_the_nodes_later_steps_until_the_restart[loopless], tests/executor/test_base_change.py::test_a_base_moved_stop_skips_the_nodes_later_steps_until_the_restart[fix-loop], tests/executor/test_base_change.py::test_a_base_moved_stop_on_an_undeclared_node_completes_it_and_spends_nothing[loopless], tests/executor/test_base_change.py::test_a_base_moved_stop_on_an_undeclared_node_completes_it_and_spends_nothing[fix-loop]

## REQ base-change-restart-target-is-backward

The system SHALL reject an `on_base_changed.restart_from` target that is
missing, is neither an execution node nor a slice group, names a node inside
a group's body, or is later than the declaring node.
enforced-by: tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[missing], tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[gate], tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[later], tests/templates/test_failure_controls.py::test_a_backward_restart_target_is_accepted[earlier], tests/templates/test_failure_controls.py::test_a_backward_restart_target_is_accepted[itself], tests/templates/test_failure_controls.py::test_a_group_is_an_accepted_restart_or_reject_target[on-base-changed], tests/templates/test_failure_controls.py::test_a_restart_target_cannot_name_a_node_inside_a_group[on-base-changed]

## REQ a-merging-node-restarts-a-base-change-before-the-final-gate

IF a node with an `mr.merge` task comes after the chain's first
`chain_finalized` gate and its `on_base_changed.restart_from` names a node
after that gate -- itself included -- THEN the system SHALL refuse the chain
as authored and a chain revision that adds such a node, and SHALL still load a
work item's chain stored before the rule.
enforced-by: tests/templates/test_revision.py::test_a_change_set_that_would_not_validate_is_refused[add-a-merge-whose-base-change-restarts-past-the-final-gate], tests/templates/test_failure_controls.py::test_a_merging_node_past_the_final_gate_restarts_a_base_change_before_it[merging-restarts-itself], tests/templates/test_failure_controls.py::test_a_merging_node_past_the_final_gate_restarts_a_base_change_before_it[merging-restarts-past-the-gate], tests/templates/test_failure_controls.py::test_a_merging_node_past_the_final_gate_restarts_a_base_change_before_it[before-the-gate], tests/templates/test_failure_controls.py::test_a_merging_node_past_the_final_gate_restarts_a_base_change_before_it[no-merge], tests/templates/test_failure_controls.py::test_a_merging_node_past_the_final_gate_restarts_a_base_change_before_it[a-snapshot-stored-before-the-rule]
origin: src/kraft/templates/models.py §Chain -- `mr.merge` answers `conflict` when its forced rebase cannot clear one; the conflict handler's resolution, restarted in place, would merge with no person seeing it.

## REQ rebase-conflict-requires-explicit-handler

The system SHALL attempt automatic rebase-conflict resolution only when the
relevant execution node's `on_base_changed` configuration declares an explicit
`on_conflict` handler, or when a retry's own refresh of the worktree conflicts
(`a-retry-hands-its-conflict-to-the-library-resolver`).
enforced-by: tests/executor/test_base_change.py::test_a_conflict_without_an_explicit_handler_is_an_ordinary_failure, tests/executor/test_base_change.py::test_a_conflict_handler_that_rebases_restarts_the_declared_span[worktree], tests/executor/test_base_change.py::test_a_conflict_handler_that_rebases_restarts_the_declared_span[in-place], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-resume], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-with-no-resolver], tests/api/test_retry_paths.py::test_a_refresh_conflict_at_the_door_is_handed_to_the_walk[retry], tests/api/test_retry_paths.py::test_a_refresh_conflict_at_the_door_is_handed_to_the_walk[resume]

## REQ a-retry-hands-its-conflict-to-the-library-resolver

WHEN a retry's refresh of the worktree hits a rebase conflict, or, with none
there, a task of the node the retry starts at hits one on the walk's first pass
over that node (a pushed branch the refresh skipped, rebased by
`draft_merge_request` after a gate rejection), and that node declares no
`on_conflict` handler, the system SHALL hand the conflict to the library's `resolve_rebase_conflict` and, once it is resolved,
rerun that node, or the span its `restart_from` names, on the new base, under
the node's and the item's caps, unless a `chain_finalized` gate comes before
that node; a resume SHALL NOT take it, nor an escalation's own retry, which
no person may be behind. WHEN the retry is at a gate, the system SHALL hand
the conflict to the execution node before that gate under the same rules,
rerun that node, reopen any approved gate between the two, and ask the
retried gate again (Kraft-np3sh), but SHALL NOT when a slice group comes
before the gate or a `chain_finalized` gate lies between them; no task of a
node before the gate SHALL take the retry's steer. WHEN the item
stopped on a rebase conflict and the retry would lend the resolver, its
refresh SHALL rebase the branch even once it is pushed (Kraft-fa14l), so a
conflict the CI wait reported reaches the resolver; it SHALL NOT force that
rebase for any other stop, nor where the resolver would not be lent. A forced
rebase that moves the base cleanly SHALL be held for the retried node, whose
walk then restarts its `on_base_changed` span as its own rebase would. On a
workspace item that forced rebase SHALL first rebase each changed member's
branch, pushed or not, onto the member's own base, under the same stop and
time cap, and commit the root's pointer to it before the root's own rebase
(Kraft-ite53); a member's move SHALL be held for the retried node as the
root's is, and a member's conflict SHALL reach the walk naming the member
(`a-workspace-members-conflict-goes-to-the-nodes-handler`) before the
root's own rebase runs; once it is resolved, the forced rebase SHALL go on to
the members after it and the root (Kraft-9h6rc). An unforced retry or a resume
SHALL NOT rebase a member.
Readers of a session's task path (the permission gate, an adopted session's caps, the straggler sweep
after a re-adoption) SHALL find the resolver's tasks under the node's and the
item's policy, and no other path the snapshot does not hold SHALL be taken for
the resolver's. The retry's steer SHALL go to the retried node, not to the
resolver, waiting on the item if the resolver fails or the restart cap is spent.
The system SHALL NOT lend it at a node that any gate comes before when no
`chain_finalized` gate comes after that node (Kraft-1l7se): the node reruns
only itself, and no final review would show a person what the resolver
changed. A workspace member's conflict in the pre-MR rebase SHALL be lent it,
or reach a handler the node declares, under the same rules
(`a-workspace-members-conflict-goes-to-the-nodes-handler`).
enforced-by: tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_goes_to_the_nodes_handler[retry-takes-the-librarys-resolver], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_goes_to_the_nodes_handler[retry-restarts-the-declared-span], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_goes_to_the_nodes_handler[retry-runs-the-shipped-resolver], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-resume], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-with-no-resolver], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-past-the-final-gate], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_goes_to_the_nodes_handler[a-retry-at-a-gate], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-at-a-gate-after-a-slice-group], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-at-a-gate-past-the-final-gate], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-at-a-gate-with-no-resolver], tests/executor/test_door_conflict.py::test_a_retrys_steer_reaches_the_node_its_resolved_conflict_reruns[a-retry-at-a-gate], tests/executor/test_door_conflict.py::test_a_retrys_steer_reaches_the_node_its_resolved_conflict_reruns[a-retry-at-a-gate-past-a-declared-handler], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-conflict-stop], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-conflict-stop-in-place], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-conflict-stop-at-a-gate], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-clean-rebase-holds-the-move], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[another-stop], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[past-the-final-review], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-members-conflict], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-members-conflict-at-a-gate], tests/test_permissions.py::test_permission_request_answers_a_retrys_conflict_resolver_from_its_nodes_policy[node-sets-no-allowlist], tests/test_permissions.py::test_permission_request_answers_a_retrys_conflict_resolver_from_its_nodes_policy[outside-the-nodes-allowlist], tests/api/test_retry_paths.py::test_a_refresh_conflict_at_the_door_is_handed_to_the_walk[retry], tests/api/test_lifecycle.py::test_a_rebase_conflict_does_not_escalate_when_disarmed[retry], tests/test_base_branch.py::test_an_escalations_self_retry_that_cannot_rebase_stops_infra[a-conflict], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[an-escalations-own-retry], tests/executor/test_door_conflict.py::test_a_resolved_conflict_past_its_restart_cap_keeps_the_steer[at-the-door], tests/executor/test_door_conflict.py::test_a_resolved_conflict_past_its_restart_cap_keeps_the_steer[in-the-walk-rerunning-the-node], tests/executor/test_door_conflict.py::test_a_resolved_conflict_past_its_restart_cap_keeps_the_steer[in-the-walk-restarting-the-span], tests/executor/test_time_cap_launches.py::test_a_session_adopted_after_a_restart_is_killed_at_its_caps_deadline[a-chain-task], tests/worker/test_reattach_sweep.py::test_an_agent_task_that_ended_across_a_restart_is_swept[a-retrys-conflict-resolver], tests/executor/test_time_cap_launches.py::test_only_a_retrys_resolver_runs_under_caps_the_snapshot_does_not_hold[a-retrys-resolver], tests/executor/test_time_cap_launches.py::test_only_a_retrys_resolver_runs_under_caps_the_snapshot_does_not_hold[outside-the-resolvers-shape], tests/executor/test_time_cap_launches.py::test_only_a_retrys_resolver_runs_under_caps_the_snapshot_does_not_hold[no-such-resolver-task-ran], tests/executor/test_time_cap_launches.py::test_only_a_retrys_resolver_runs_under_caps_the_snapshot_does_not_hold[on-a-node-that-declares-on_conflict], tests/executor/test_time_cap_launches.py::test_only_a_retrys_resolver_runs_under_caps_the_snapshot_does_not_hold[not-exactly-the-resolvers-shape], tests/executor/test_door_conflict.py::test_a_retrys_steer_reaches_the_node_its_resolved_conflict_reruns[a-retrys-steer], tests/executor/test_door_conflict.py::test_a_retrys_steer_reaches_the_node_its_resolved_conflict_reruns[after-a-rejection], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[a-retry-lends-the-resolver], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[a-resume], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[an-escalations-own-retry], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[a-retry-at-an-earlier-node], tests/executor/test_door_conflict.py::test_a_resolved_conflicts_restart_resets_cap_counters_only_for_a_person[an-agents-retry-keeps-them-in-the-walk], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[a-retry-restarts-the-declared-span], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[the-lent-resolver-fails], tests/executor/test_door_conflict.py::test_a_retried_nodes_own_conflict_goes_to_the_library_resolver[a-lent-node-fails-with-no-conflict], tests/executor/test_door_conflict.py::test_a_conflict_the_door_resolved_is_the_retrys_one_lend, tests/executor/test_door_conflict.py::test_a_resolved_conflicts_restart_resets_cap_counters_only_for_a_person[an-agents-retry-keeps-them-rerunning-the-node], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_with_no_handler_stops_for_a_human[a-retry-after-a-gate-with-no-final-review-ahead], tests/test_builtins_rebase_members.py::test_a_member_conflict_stops_the_item_naming_the_member, tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-lent-resolver], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-declared-handler], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-node-with-a-fix-loop]
origin: src/kraft/executor/walk.py §_door_conflict -- Omid's decision (Kraft-fese8): a retry is someone choosing to go on, so the retry resolves the conflict; the default chain names no handler and keeps naming none.

## REQ final-review-names-a-conflict-no-approval-covers

WHEN a conflict handler, declared or lent by a retry, resolves a rebase
conflict, the system SHALL record it with the node, which handler resolved it,
and the files both the base and the branch changed, a renamed file by its old
name too, or for a workspace member's conflict the member and the files git
left unmerged in it, and SHALL keep that record when the restart it asks for is past its
cap; and WHEN a `chain_finalized` gate with an artifact opens, the system SHALL
put a section naming every such resolution since a person last approved that
gate at the top of its document, saying so when no such file could be read,
replacing the one an earlier request wrote, and SHALL remove it once a person
has approved that gate since them all. Another gate's approval, or an agent's
or an assistant's, SHALL NOT end it, and a worker that writes in the
document's folder SHALL NOT be able to keep the section from being written.

IF that gate names no artifact, has no document, or its document is a
worker's, or the write fails, THEN the system SHALL record those resolutions'
nodes on the gate's request and name them among the item's concerns while the
item waits at that request's gate.
enforced-by: tests/executor/test_door_conflict.py::test_the_final_review_names_a_conflict_a_resolver_resolved[the-brief-is-missing], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[the-document-is-a-workers], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[there-is-no-document], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[a-final-review-with-no-artifact], tests/api/test_board.py::test_concerns_reach_the_detail_payload[a-resolution-the-review-could-not-name], tests/api/test_board.py::test_concerns_reach_the_detail_payload[named-since], tests/api/test_board.py::test_concerns_reach_the_detail_payload[no-longer-waiting-at-that-gate], tests/executor/test_door_conflict.py::test_the_final_review_names_a_conflict_a_resolver_resolved[the-lent-resolver], tests/executor/test_door_conflict.py::test_the_final_review_names_a_conflict_a_resolver_resolved[the-nodes-own-on-conflict], tests/executor/test_door_conflict.py::test_the_final_review_names_a_conflict_a_resolver_resolved[the-branch-renamed-what-the-base-changed], tests/executor/test_door_conflict.py::test_the_final_review_names_a_conflict_a_resolver_resolved[the-old-base-is-unreachable], tests/executor/test_door_conflict.py::test_the_final_review_names_a_conflict_a_resolver_resolved[the-restart-cap-is-spent], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[resolved-since-a-person-approved-an-earlier-gate], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[a-person-approved-the-final-review-since], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[a-person-approved-another-gate-since], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[only-an-assistant-approved-the-final-review-since], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[only-an-agent-approved-the-final-review-since], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[resolved-by-the-nodes-own-handler], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[resolved-in-a-workspace-member], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[nothing-resolved], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[a-gate-that-is-not-the-final-review], tests/executor/test_gates_documents.py::test_the_final_review_names_a_conflict_no_approval_covers[a-worker-planted-the-temp-name-it-could-guess]
origin: src/kraft/executor/gates.py §flag_resolved_conflicts -- Omid's decision (Kraft-1l7se): a node that reruns only itself after a resolved conflict leaves the gates before it approved; keep that, and flag the resolution at the final review instead of reopening them.

## REQ an-unfinished-rebase-is-not-a-resolved-conflict

IF a conflict handler reports success while the worktree holds a git operation
in progress or its HEAD is off the item's branch (for a workspace member's
conflict, the member's checkout), THEN the system SHALL stop the
item with a conflict stop instead of restarting its span; for an operation in
progress, the reason names the `git checkout -f` of the item's branch that
recovers it, except in the person's own checkout, where it never does.
IF the root's worktree, or the person's own checkout for an in-place item,
then contains the new base but has lost a commit the item's branch had before
the handler, one found neither by patch nor by the author, date, message and
files a rebase keeps, THEN the system SHALL stop the item with a conflict stop
naming the lost commits, as it does for a workspace member's.
enforced-by: tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[the-branch-reset-to-its-base], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[an-item-commit-dropped], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[in-place-branch-reset-to-its-base], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[rebase-left-paused], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[head-left-detached], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[rebase-state-left], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[in-place-rebase-left-paused], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-rebase-left-under-way], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-member-left-off-its-branch]
origin: src/kraft/executor/walk.py §_resolve_conflict -- Kraft-bih7g: a rebase paused on its conflict leaves HEAD detached on the new base, which the ancestry check alone took for a finished one. Kraft-0w6hn: a handler that reset the root onto its base passed the same check with the item's commits gone.

## REQ a-workspace-members-conflict-goes-to-the-nodes-handler

WHEN a workspace member's pre-MR rebase (`kraft.mr_rebase`), a forge
task's forced rebase of the member (the CI wait's, the merge's), or a retry's
forced rebase of a conflict stop (Kraft-ite53) conflicts in a node that has a
conflict handler, declared or lent by a retry, the system SHALL hand it to that
handler, at a gate the handler of the execution node before it, as for the
root's, taking a forge task's member from the `conflicting member:` line of its
`conflict` session's log, and a root's conflict, or a line it cannot read
(logged), to the root's handler as before;
briefed on the member's checkout, the item's branch there, the member's own
base `origin/<base>` and the files git left unmerged, and SHALL believe it
only when the member then holds no git operation in progress, its HEAD on the
item's branch, that base contained, its HEAD moved from where it was before
the handler (Kraft-3stmj), and every commit the item had there before
the handler still present, by patch or by the author, date and message a
rebase keeps. Before it reads the member, the system SHALL refuse a sandboxed
worktree holding a repository Kraft did not create, as the straggler sweep
does. Resolved, the system SHALL commit the root's pointer to the member's
rebased head as the pre-MR rebase commits one, and SHALL stop when that commit
did not land or the root is off the item's branch; it SHALL then
record the resolution naming the member, leave the item's `base_ref`
unchanged, and restart as for the root's own conflict. A retry's forced rebase
SHALL first go on (Kraft-9h6rc): each member after the resolved one that has
not reached its base, then the root, moving `base_ref` with it, a further
conflict going to the same handler; a member that conflicts again after its
handler resolved it SHALL stop the item for a person, so no handler is run
more than once per member and once for the root, and any other failure of
that rebase SHALL stop the item for a person as `infra`. Otherwise it SHALL stop
the item for a person, naming the member, its files and its own base; so SHALL
a retry's member conflict that reaches a node with no handler. WHEN the
forge still reads a conflict at the merge after a clean forced rebase, in a
node with no `on_base_changed`, the session's cause SHALL say the rebase was
clean, for every target; for a workspace member the cause SHALL also name the
member, and the session SHALL name it in the same line as a failed rebase,
with no files (Kraft-3stmj).
enforced-by: tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[a-lent-resolver-that-moves-nothing-the-merge-rebased-cleanly], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[no-handler-the-merge-rebased-cleanly], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[no-fix-loop-the-merge-rebased-cleanly], tests/adapters/forge/test_waits.py::test_merge_waits_when_the_rebased_head_still_reads_conflicting[a-settled-head], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-declared-handler], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-lent-resolver], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-node-with-a-fix-loop], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-handler-fails], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-lent-resolver-fails], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-rebase-left-under-way], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-member-left-off-its-branch], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-member-not-rebased], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-root-left-off-its-branch], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[rebased-but-reported-failed], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[one-file-of-two-resolved], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-member-reset-to-its-base], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-member-commit-dropped], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-member-recommitted-empty], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-repoint-did-not-land], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-handler-asks], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[the-ci-wait], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[the-merge], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[the-ci-wait-handler-fails], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[the-merge-handler-fails], tests/executor/test_walk_forge_member_conflict.py::test_the_walk_reads_a_members_conflict_from_its_forge_tasks_log[one-task], tests/executor/test_walk_forge_member_conflict.py::test_the_walk_reads_a_members_conflict_from_its_forge_tasks_log[the-second-of-two-tasks], tests/executor/test_walk_forge_member_conflict.py::test_the_walk_reads_a_members_conflict_from_its_forge_tasks_log[not-json], tests/executor/test_walk_forge_member_conflict.py::test_the_walk_reads_a_members_conflict_from_its_forge_tasks_log[a-field-missing], tests/executor/test_walk_forge_member_conflict.py::test_a_workspace_roots_conflict_at_a_forge_tasks_rebase_stays_the_roots, tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-forced-retry-to-a-declared-handler], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-forced-retry-to-the-lent-resolver], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-forced-retry-at-a-gate], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-forced-retry-with-no-handler], tests/api/test_retry_paths.py::test_a_retry_of_a_conflict_stop_rebases_the_pushed_branch[a-members-conflict], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-forced-retry-rebases-the-root-after-the-member], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-forced-retry-hands-the-roots-conflict-on], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[a-member-that-conflicts-again-stops], tests/executor/test_door_conflict.py::test_a_workspace_members_conflict_goes_to_the_nodes_handler[the-rebase-after-it-fails]
origin: src/kraft/executor/walk.py §_resolve_member_conflict -- Omid's decision (Kraft-uf9ul): build the member resolver. Kraft-4s56z had made a member's conflict stop for a person, because the handler was briefed on, and checked in, the root's checkout. The handler still runs in the root, whose launch mounts every member; its note says where to work.

## REQ a-ci-wait-conflict-stop-names-its-files

WHEN a forge task's forced rebase conflicts in a fix-loop node with no
`on_conflict` handler, the system SHALL stop the item as a conflict naming the
files git left unmerged, in its reason and its facts, and SHALL NOT take a
pipeline's line for the cause; a rebase that failed with no file named SHALL
say it could not rebase, with no facts, not that it conflicted. A workspace
member's files SHALL be named from the item's checkout (`<member>/<path>`), and
the reason SHALL say to rebase in that member onto its own base.
enforced-by: tests/executor/test_walk_forge_cause.py::test_an_in_process_blind_failure_opens_no_fix_cycle_of_its_own[a-rebase-conflict-in-the-ci-wait], tests/executor/test_walk_forge_cause.py::test_an_in_process_blind_failure_opens_no_fix_cycle_of_its_own[a-ci-wait-rebase-that-rebased-nothing], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[no-handler], tests/executor/test_walk_forge_member_conflict.py::test_a_members_conflict_at_a_forge_tasks_rebase_goes_to_the_nodes_handler[no-handler-nothing-rebased]
origin: src/kraft/executor/walk.py §walk_node -- Kraft-eamnc: the stop named a pipeline line and a reinstall for a merge conflict.

## REQ resolved-conflict-restarts-from-base-change-target

When an explicit conflict handler resolves a conflict and changes the worktree
base, the system SHALL apply that node's `on_base_changed` restart behaviour.
enforced-by: tests/executor/test_base_change.py::test_a_conflict_handler_that_rebases_restarts_the_declared_span[worktree], tests/executor/test_base_change.py::test_a_conflict_handler_that_rebases_restarts_the_declared_span[in-place], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[did-not-rebase], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[failed], tests/executor/test_base_change.py::test_a_conflict_handler_that_did_not_resolve_it_stops_for_a_human[asked]

## REQ policy-is-layered-by-execution-scope

The effective task policy SHALL resolve from instance policy through repository,
chain, node, step, and task policy overrides, from broadest scope to narrowest
scope, and then through the work item's own override. The work
item's operational values (timeouts, retry and wait timing, harness selection)
SHALL apply after the chain's scopes, so they replace what the chain authored
within the administrator maxima. Its safety values SHALL combine independently
of order: an allowlist intersects, a deny list unions, and a sandbox, once set,
cannot change. A work item's safety value SHALL therefore only tighten, and
SHALL NOT be refused because a narrower scope already narrowed the same field.
A cap -- a time cap or a budget, each capping its own scope
-- SHALL tighten every looser scope under it and SHALL be refused above the cap
it lands on.
enforced-by: tests/test_policy.py::test_policy_overrides_compose_and_a_narrower_layer_cannot_widen_a_broader_one, tests/templates/test_policy_scopes.py::test_a_narrower_scope_narrows_what_it_inherits, tests/templates/test_policy_scopes.py::test_each_task_resolves_policy_from_the_scopes_it_sits_in[task], tests/templates/test_policy_scopes.py::test_each_task_resolves_policy_from_the_scopes_it_sits_in[task-recovery-sits-in-its-task], tests/templates/test_policy_scopes.py::test_each_task_resolves_policy_from_the_scopes_it_sits_in[fix-loop-sits-in-its-node], tests/templates/test_policy_scopes.py::test_each_task_resolves_policy_from_the_scopes_it_sits_in[auto-review-sits-in-its-gate], tests/api/test_repository_policy.py::test_the_repository_layer_folds_in_the_entrys_own_deny_tools_and_sandbox, tests/templates/test_item_policy.py::test_an_item_override_binds_the_scopes_it_addresses_and_touches_nothing_stored, tests/templates/test_item_policy.py::test_an_items_safety_value_only_tightens_whatever_it_lands_on[allowlist-wider-than-a-narrower-task-intersects], tests/templates/test_item_policy.py::test_an_override_past_its_bounds_is_refused_naming_the_field[budget-above-the-ceiling], tests/templates/test_item_policy.py::test_a_retry_may_narrow_a_task_below_the_items_allowlist
origin: src/kraft/templates/models.py §MaterializedChain.policy_for -- the chain's policy (instance → repository → chain, folded at materialization) with each enclosing node, step and task override applied, then the work item's own override (`policy.WorkItemPolicy.apply_to`, Kraft-ab1bh): item-wide, then each enclosing path's. The order is settled: the spec's instance → repository → work item → chain would let any value the chain authors override the item's, so an operator could not lengthen an authored wait or raise an authored fix-loop cap; applying the item layer last for its operational values keeps that, and meeting its safety values keeps "only tightens" without a refusal that depends on which scope narrowed first.

## REQ policy-has-defaults-and-administrator-maxima

The instance policy SHALL distinguish inheritable operational defaults from
non-overridable administrator safety maxima. A `defaults:` value SHALL NOT
exceed its `maxima:` counterpart. A `maxima:` field left unset SHALL bound
nothing: `allowed_harnesses` with no administrator maximum permits an override
naming any harness.
enforced-by: tests/test_policy.py::test_template_policy_cannot_widen_allowed_tools, tests/test_policy.py::test_work_item_policy_may_exceed_default_within_admin_maximum, tests/test_policy.py::test_default_timeout_above_its_maximum_is_rejected, tests/test_policy.py::test_default_max_attempts_above_its_maximum_is_rejected, tests/test_policy.py::test_default_harnesses_outside_its_maximum_are_rejected, tests/test_policy.py::test_unset_harness_maximum_bounds_nothing

## REQ template-policy-cannot-relax-safety-ceilings

Template policy overrides SHALL only tighten inherited safety ceilings,
including budgets, allowed tools, permissions, and repository access.

The split between a safety ceiling and an operational value is a rule, not the
membership of these examples. A **safety ceiling** may only tighten, against the
inherited value: `allowed_tools`. A **budget** (`token_budget`, `budget_usd`) is
a scope's own cap: it may not exceed its parent scope's or its level's
administrator maximum, but a level's default is not a parent. An **operational value** may
move in either direction, bounded by an explicitly configured administrator
maximum rather than by the inherited value: timeouts, retry and wait timing, and
`allowed_harnesses`. A field absent from `maxima:` is unbounded.
enforced-by: tests/test_policy.py::test_template_policy_cannot_widen_allowed_tools, tests/test_policy.py::test_template_policy_can_narrow_allowed_tools, tests/test_policy.py::test_template_policy_cannot_exceed_token_budget_ceiling, tests/test_policy.py::test_token_budget_moves_within_the_maximum_not_the_inherited_value, tests/test_policy.py::test_deny_tools_only_accumulate_down_the_layers, tests/test_policy.py::test_a_sandbox_once_set_cannot_be_changed_by_a_narrower_layer, tests/templates/test_policy_scopes.py::test_materialization_refuses_a_scope_that_relaxes_what_it_inherits[node-widens-chain], tests/templates/test_policy_scopes.py::test_materialization_refuses_a_scope_that_relaxes_what_it_inherits[task-widens-step], tests/templates/test_policy_scopes.py::test_materialization_refuses_a_scope_that_relaxes_what_it_inherits[step-raises-node-budget], tests/templates/test_policy_scopes.py::test_materialization_refuses_a_scope_that_relaxes_what_it_inherits[task-swaps-step-sandbox], tests/test_permissions.py::test_permission_request_answers_from_the_tasks_resolved_policy[empty-allowlist], tests/test_permissions.py::test_permission_request_answers_from_the_tasks_resolved_policy[denied-beats-allowlisted], tests/executor/test_policy_enforcement.py::test_a_tasks_resolved_tool_policy_reaches_its_launch, tests/executor/test_policy_enforcement.py::test_token_budget_refuses_the_next_agent_launch[at]

## REQ sandbox-wraps-the-whole-work-item

A sandbox set at any scope of a work item SHALL wrap every project-controlled
launch of that item: every task, recovery, judge, escalation turn, gate review,
test scope, area setup and the repository's `setup_command`; under a sandbox
`network` policy the `setup_command` SHALL reach out through the `install`
phase's lists, never the `runtime` phase's. No launch SHALL
run on the host once the item has a sandbox, and a missing sandbox runtime
SHALL stop the item for a human rather than fall back to the host. Two
scopes setting different sandboxes SHALL be refused when the chain is built,
naming both scopes; a work item's own policy override is one of those scopes.
A launch whose sandbox cannot be resolved SHALL stop as its own `config_error`
session naming the cause, and launch nothing.
enforced-by: tests/executor/test_policy_enforcement_config_errors.py::test_a_task_whose_sandbox_cannot_be_resolved_stops_as_its_own_session[subprocess], tests/executor/test_policy_enforcement_config_errors.py::test_a_task_whose_sandbox_cannot_be_resolved_stops_as_its_own_session[builtin], tests/executor/test_policy_enforcement_config_errors.py::test_a_task_whose_sandbox_cannot_be_resolved_stops_as_its_own_session[agent], tests/executor/test_policy_enforcement_config_errors.py::test_a_gate_review_whose_sandbox_cannot_be_resolved_stops_as_its_own_session, tests/executor/test_policy_enforcement_config_errors.py::test_an_escalation_whose_sandbox_cannot_be_resolved_stops_as_its_own_session[manual], tests/executor/test_policy_enforcement.py::test_a_work_items_own_sandbox_wraps_the_whole_item, tests/executor/test_policy_enforcement.py::test_a_work_items_sandbox_that_conflicts_with_the_chains_is_refused, tests/executor/test_policy_enforcement.py::test_a_sandbox_on_one_task_wraps_every_launch_of_the_item[sandbox0-expected0], tests/executor/test_policy_enforcement.py::test_a_sandbox_on_one_task_wraps_every_launch_of_the_item[None-None], tests/executor/test_policy_enforcement.py::test_an_escalation_turn_runs_in_a_sandbox_another_node_set[manual], tests/executor/test_policy_enforcement.py::test_a_gate_reviewer_runs_in_a_sandbox_another_node_set, tests/executor/test_policy_enforcement.py::test_two_scopes_asking_for_different_sandboxes_are_refused_at_build[another-task], tests/executor/test_policy_enforcement.py::test_two_scopes_asking_for_different_sandboxes_are_refused_at_build[another-node], tests/executor/test_policy_enforcement.py::test_an_item_filed_with_two_sandboxes_stops_rather_than_pick_one, tests/executor/test_setup_in_sandbox.py::test_the_walk_runs_both_setups_in_the_items_sandbox[entry0-expected0], tests/executor/test_setup_in_sandbox.py::test_a_sandboxed_item_without_docker_stops_for_a_human, tests/executor/test_setup_in_sandbox.py::test_test_scopes_and_their_area_setup_launch_in_the_items_sandbox[entry0-expected0], tests/worker/test_backends.py::test_a_setup_command_under_network_uses_the_install_list_not_runtime
origin: src/kraft/executor/dispatch.py §item_sandbox -- Omid's decision (Kraft-h10e5, Kraft-p8nem): a sandbox is a safety ceiling that only tightens, and once one task has run in it the worktree is the worker's to write, so every later host-side launch would run what it wrote. `item_sandbox` is the one resolution every launch reads; `ResolvedChain.check_scopes` refuses two.


## REQ host-git-never-runs-worker-planted-code

Host-side git that Kraft runs on a work item's worktree SHALL NOT run a
program or load config that a sandboxed worker could have written. It SHALL
NOT enter a repository nested in the worktree. A sandboxed item whose worktree
holds a nested repository Kraft did not create SHALL stop for a human, naming
its paths, before host git touches it. While a sandboxed session is live, no
host git SHALL read that worktree. A sandboxed worker SHALL NOT change any ref
of the operator's repository: its ref writes land in a store of its own, and
only its item branch reaches the repository, moved by Kraft with a
compare-and-swap when the session ends or a restart finds it. What that
compare-and-swap trusts SHALL live where the worker cannot write, a sandboxed
setup command SHALL NOT move any branch, and a worker SHALL NOT be able to
mount a host directory into a later launch. Kraft SHALL NOT continue or
abort a git operation it did not start, and SHALL NOT commit, rebase or push
from a worktree whose HEAD does not name the item's branch.
A sandboxed workspace item's members SHALL be checked out from their connected
repositories, and host git SHALL NOT run in a member whose checkout is not the
one Kraft created.
enforced-by: tests/test_builtins.py::test_planted_operation_state_never_moves_an_operator_ref[rebase-merge], tests/test_builtins.py::test_planted_operation_state_never_moves_an_operator_ref[rebase-apply], tests/test_builtins.py::test_planted_operation_state_never_moves_an_operator_ref[MERGE_AUTOSTASH-restore_branch], tests/test_builtins.py::test_planted_operation_state_never_moves_an_operator_ref[MERGE_AUTOSTASH-commit_stragglers], tests/test_builtins.py::test_kraft_refuses_to_act_on_an_operation_in_progress[rebase-merge], tests/test_builtins.py::test_kraft_refuses_to_act_on_an_operation_in_progress[MERGE_HEAD], tests/test_builtins.py::test_kraft_refuses_to_act_on_an_operation_in_progress[CHERRY_PICK_HEAD], tests/test_builtins.py::test_kraft_refuses_to_act_on_an_operation_in_progress[REVERT_HEAD], tests/test_builtins.py::test_kraft_refuses_to_act_on_an_operation_in_progress[BISECT_LOG], tests/test_builtins.py::test_kraft_refuses_to_act_on_an_operation_in_progress[sequencer], tests/test_builtins.py::test_a_planted_head_never_rebases_another_branch, tests/test_builtins_rebase_members.py::test_planted_state_in_a_members_admin_dir_never_moves_an_operator_ref[rebase-merge-member], tests/test_builtins_rebase_members.py::test_planted_state_in_a_members_admin_dir_never_moves_an_operator_ref[planted-head-member], tests/test_builtins_rebase_members.py::test_planted_state_in_a_members_admin_dir_never_moves_an_operator_ref[MERGE_AUTOSTASH-restore_branch-member], tests/test_builtins_rebase_members.py::test_planted_state_in_a_members_admin_dir_never_moves_an_operator_ref[MERGE_AUTOSTASH-commit_stragglers-member], tests/test_builtins_rebase_members.py::test_planted_state_in_a_members_admin_dir_never_moves_an_operator_ref[MERGE_AUTOSTASH-pointer_bump-member], tests/test_builtins_rebase.py::test_mr_rebase_stops_for_a_person_on_an_operation_in_progress[base-moved], tests/adapters/forge/test_run_chain.py::test_planted_operation_state_at_a_conflict_rebase_stops_for_a_person[mr.ci], tests/adapters/forge/test_run_chain.py::test_planted_operation_state_at_a_conflict_rebase_stops_for_a_person[mr.merge], tests/test_builtins.py::test_a_planted_root_head_never_takes_the_members_repoint, tests/test_builtins.py::test_restore_branch_raises_when_it_cannot_restore, tests/adapters/forge/test_git.py::test_a_host_commit_never_lands_on_a_planted_head[commit_stragglers], tests/adapters/forge/test_git.py::test_a_host_commit_never_lands_on_a_planted_head[pointer_bump], tests/worker/test_refstore.py::test_a_worker_moving_main_in_its_store_never_moves_the_repositorys_main, tests/worker/test_refstore.py::test_sync_never_overwrites_a_branch_that_moved_in_the_repository, tests/worker/test_refstore.py::test_what_the_compare_and_swap_trusts_is_never_the_workers_to_write, tests/worker/test_refstore.py::test_a_setup_command_mounts_the_store_and_never_publishes, tests/worker/test_refstore.py::test_a_symlinked_ref_in_the_store_is_never_followed, tests/worker/test_refstore.py::test_a_symlinked_ref_directory_is_never_followed, tests/worker/test_refstore_docker.py::test_a_sandboxed_worker_moves_only_its_own_branch[docker], tests/worker/backends/test_docker.py::test_docker_argv_mounts_the_ref_store_over_the_repo_gitdir, tests/worker/backends/test_docker.py::test_docker_argv_keeps_objects_info_read_only[present], tests/worker/backends/test_docker.py::test_docker_argv_keeps_objects_info_read_only[missing], tests/adapters/test_subprocess.py::test_run_task_publishes_the_branch_a_sandboxed_session_committed[published], tests/adapters/test_subprocess.py::test_run_task_publishes_the_branch_a_sandboxed_session_committed[host-moved], tests/executor/test_setup_in_sandbox.py::test_a_sandboxed_setup_command_mounts_the_ref_store_and_publishes_nothing, tests/worker/test_reattach.py::test_a_session_found_dead_publishes_its_sandboxed_branch, tests/worker/test_host_git_trust.py::test_assert_clean_never_runs_a_filter_planted_behind_a_gitlink, tests/worker/test_host_git_trust.py::test_no_host_call_runs_a_program_planted_in_a_nested_repository[filter-clean], tests/worker/test_host_git_trust.py::test_no_host_call_runs_a_program_planted_in_a_nested_repository[filter-process], tests/worker/test_host_git_trust.py::test_no_host_call_runs_a_program_planted_in_a_nested_repository[textconv], tests/worker/test_host_git_trust.py::test_no_host_call_runs_a_program_planted_in_a_nested_repository[diff-command], tests/worker/test_host_git_trust.py::test_no_host_call_runs_a_program_planted_in_a_nested_repository[include-path], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[filter-clean-old-modules], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[textconv-old-modules], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[include-path-old-modules], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[gpg-old-modules], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[hooks-old-modules], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[ssh-command-old-modules], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[filter-clean-admin-config], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[hooks-admin-hooks], tests/worker/test_host_git_trust.py::test_a_setup_command_cannot_seed_a_members_gitdir, tests/worker/test_planted_repos.py::test_the_hardened_environment_pins_every_recursion_setting_and_the_hooks, tests/worker/test_planted_repos.py::test_push_keeps_every_pin_the_hooks_path_included, tests/worker/test_planted_repos.py::test_the_sweep_leaves_an_undeclared_nested_repository_out, tests/worker/test_planted_repos.py::test_the_sweep_stages_a_declared_mount_and_never_enters_it_on_status, tests/worker/test_planted_repos.py::test_a_planted_repository_stops_a_sandboxed_item_naming_its_path, tests/executor/test_planted_repo_stops.py::test_a_member_drift_stops_the_next_task_before_it_launches[sandboxed], tests/executor/test_planted_repo_stops.py::test_an_old_layout_member_stops_the_walk_before_host_git_runs[a-workspace-snapshot-frozen-sandboxed], tests/worker/test_planted_repos.py::test_an_unreadable_index_stops_rather_than_reads_as_clean, tests/worker/test_planted_repos.py::test_host_git_waits_only_for_a_live_sandboxed_session[live-and-sandboxed], tests/executor/test_planted_repo_stops.py::test_a_planted_repository_stops_the_next_task_before_it_launches[sandboxed], tests/executor/test_planted_repo_stops.py::test_the_review_package_is_not_read_while_a_sandboxed_co_task_runs[sandboxed], tests/executor/test_planted_repo_stops.py::test_the_straggler_sweep_leaves_a_sandboxed_worktree_alone[sandboxed-live], tests/executor/test_planted_repo_stops.py::test_the_straggler_sweep_leaves_a_sandboxed_worktree_alone[sandboxed-planted], tests/executor/test_planted_repo_stops.py::test_the_diagnosis_bundle_reads_no_status_while_a_sandboxed_session_runs[sandboxed], tests/api/test_diff.py::test_diff_waits_for_a_live_sandboxed_session[sandboxed], tests/worker/test_refstore.py::test_a_member_store_publishes_only_the_item_branch_into_its_repository[own-repository], tests/worker/test_refstore.py::test_a_member_store_publishes_only_the_item_branch_into_its_repository[inside-the-roots-gitdir], tests/worker/backends/test_docker.py::test_docker_argv_mounts_each_member_like_the_root[own-repository], tests/worker/backends/test_docker.py::test_docker_argv_mounts_each_member_like_the_root[inside-the-roots-gitdir], tests/worker/backends/test_docker.py::test_member_mounts_come_from_the_store_not_the_gitfile, tests/adapters/test_subprocess_workspace.py::test_run_task_publishes_every_member_branch_a_sandboxed_session_committed, tests/adapters/test_subprocess_workspace.py::test_a_sandboxed_launch_not_given_its_members_checkout_never_starts, tests/executor/test_dispatch_sandbox_checkout.py::test_every_sandboxed_run_is_handed_the_whole_checkout[subprocess], tests/executor/test_dispatch_sandbox_checkout.py::test_every_sandboxed_run_is_handed_the_whole_checkout[agent], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[filter-clean-admin-config-worktree-config], tests/worker/test_host_git_trust.py::test_no_host_path_runs_a_program_planted_for_a_member[include-path-admin-config-worktree-config], tests/worker/test_refstore_docker.py::test_a_sandboxed_workspace_worker_commits_in_root_and_member[docker-own-repository], tests/worker/test_refstore_docker.py::test_a_sandboxed_workspace_worker_commits_in_root_and_member[docker-inside-the-roots-gitdir], tests/test_escalate_sandbox.py::test_a_member_symlinked_to_another_worktree_never_launches_a_turn[member], tests/test_escalate_sandbox.py::test_a_member_symlinked_to_another_worktree_never_launches_a_turn[gitfile], tests/worker/test_planted_repos.py::test_a_member_symlinked_into_another_worktree_never_yields_that_ones_admin_dir[gitfile-own], tests/worker/test_planted_repos.py::test_a_member_symlinked_into_another_worktree_never_yields_that_ones_admin_dir[member-None], tests/worker/backends/test_docker.py::test_a_member_reached_through_a_symlink_is_never_mounted, tests/worker/test_refstore.py::test_a_mount_point_is_never_made_through_what_a_worker_left_in_the_store, tests/executor/test_setup_in_sandbox.py::test_a_sandboxed_setup_command_given_no_checkout_never_runs, tests/executor/test_setup_in_sandbox.py::test_the_walk_mounts_a_workspace_members_in_its_entry_setup, tests/worker/test_planted_repos.py::test_kraft_created_members_pass_and_their_pointer_moves_are_not_planted, tests/worker/test_planted_repos.py::test_a_member_whose_gitfile_names_another_gitdir_is_foreign, tests/worker/test_planted_repos.py::test_a_member_whose_admin_dir_leads_to_another_common_gitdir_is_foreign, tests/worker/test_planted_repos.py::test_a_member_reached_through_a_symlinked_parent_is_foreign, tests/worker/test_planted_repos.py::test_an_old_layout_member_is_foreign, tests/worker/test_planted_repos.py::test_a_connected_path_that_is_only_a_directory_in_another_repository_has_no_gitdirs, tests/executor/test_walk_sandboxed_workspace.py::test_a_sandboxed_workspace_item_walks_to_merged_with_its_pointer_bumped[fake], tests/executor/test_walk_sandboxed_workspace.py::test_a_sandboxed_workspace_item_walks_to_merged_with_its_pointer_bumped[docker], tests/adapters/forge/test_git.py::test_push_runs_no_hook_even_one_the_person_installed[checkout], tests/adapters/forge/test_git.py::test_push_runs_no_hook_even_one_the_person_installed[linked-worktree]
origin: src/kraft/worker/sandbox.py -- Kraft-dshto, Kraft-nx4id, Kraft-69rwp; src/kraft/worker/refstore.py -- the 2026-09-28 sandbox review: a sandboxed worker moved the host's `main` with `git update-ref`.

## REQ sandboxed-policy-never-fails-open

A sandboxed launch SHALL enforce its tool policy inside the container or be
refused. A policy held by Kraft's permission hook SHALL be refused under a
sandbox without `network:`; under `network:` the hook SHALL be the `kraft`
shim, mounted read-only into every such launch whatever its policy, and never
the host's interpreter; the shim SHALL answer with the harness's own deny
whenever Kraft does not answer. A codex hook SHALL be trusted by the codex the
session runs, the image's own, or the launch refused: codex skips an
untrusted hook and runs the call. It SHALL be listed enabled and trusted by
the very flags the launch carries, whatever codex config a worker wrote under
its HOME. The Cursor hook file SHALL never be written through a symlink. A harness that asks Kraft's gate through an
MCP tool on every launch (claude) SHALL be refused under a sandbox without
`network:`, and under it SHALL be given the session's own MCP server alone. A
rules file a launch's CLI reads SHALL be mounted read-only into it, and the
Cursor hook entry Kraft writes into `.cursor/hooks.json` SHALL deny when the
hook crashes or times out. A sandboxed agent launch with no `network:` SHALL be
refused, whatever the harness, unless the sandbox sets `unrestricted_network:
true`, which SHALL be refused together with `network:`.
enforced-by: tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[amp], tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[antigravity], tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[claude], tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[codex], tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[cursor], tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[gemini], tests/adapters/test_agent_sandbox.py::test_a_sandbox_without_network_is_refused_unless_unrestricted[opencode], tests/adapters/test_hook_install.py::test_a_worker_planted_codex_config_cannot_switch_the_hook_off[disabled], tests/adapters/test_hook_install.py::test_a_worker_planted_codex_config_cannot_switch_the_hook_off[hooks-off], tests/adapters/test_hook_install.py::test_codex_that_cannot_trust_the_hook_is_an_error[stuck-disabled-not enabled], tests/adapters/test_hook_install.py::test_a_planted_symlink_is_refused_and_nothing_is_written_through_it[file], tests/adapters/test_hook_install.py::test_a_planted_symlink_is_refused_and_nothing_is_written_through_it[dir], tests/worker/test_shim.py::test_the_hook_fails_closed_in_its_harness_own_deny[unreachable-codex], tests/worker/test_shim.py::test_the_hook_fails_closed_in_its_harness_own_deny[refused-codex], tests/worker/test_shim.py::test_the_hook_fails_closed_in_its_harness_own_deny[unreachable-cursor], tests/adapters/test_agent_codex_hook.py::test_a_sandboxed_codex_whose_image_cannot_vouch_for_the_hook_is_refused[runtime-refuses-SELinux], tests/adapters/test_agent_codex_hook.py::test_a_sandboxed_codex_whose_image_cannot_vouch_for_the_hook_is_refused[run-fails-exited before answering], tests/adapters/test_agent_codex_hook.py::test_a_sandboxed_codex_whose_image_cannot_vouch_for_the_hook_is_refused[image-codex-distrusts-did not trust], tests/adapters/test_agent_sandbox.py::test_claude_in_a_sandbox_without_network_is_refused_before_launch, tests/adapters/test_agent_sandbox.py::test_claude_under_network_asks_its_session_mcp_server_alone[network], tests/worker/test_callbacks_docker.py::test_a_codex_hook_in_the_container_is_denied_by_the_daemon[docker-probed], tests/adapters/test_agent_sandbox.py::test_a_hook_enforced_policy_is_refused_in_a_sandbox_without_network[deny-codex], tests/adapters/test_agent_sandbox.py::test_a_hook_enforced_policy_is_refused_in_a_sandbox_without_network[deny-cursor], tests/adapters/test_agent_sandbox.py::test_a_hook_enforced_policy_is_refused_in_a_sandbox_without_network[allowlist-codex], tests/adapters/test_agent_sandbox.py::test_a_hook_enforced_policy_is_refused_in_a_sandbox_without_network[allowlist-cursor], tests/adapters/test_agent_codex_hook.py::test_a_sandboxed_codex_under_network_hooks_through_the_shim, tests/worker/backends/test_docker_relay.py::test_a_launch_under_network_joins_its_relay_and_mounts_the_shim, tests/adapters/test_agent_sandbox.py::test_an_amp_rules_file_is_mounted_read_only_in_the_sandbox, tests/adapters/test_hook_install.py::test_installed_once_and_never_seen_by_git, tests/worker/backends/test_bwrap.py::test_probe_explains[trial-fails]
origin: src/kraft/adapters/agent.py §run_agent_task -- the 2026-09-28 sandbox review: codex's hook, a host interpreter path, crashed in the container and allowed a denied command; amp ignored its unmounted settings file.

## REQ sandbox-runtime-never-silently-weakens

A sandboxed launch SHALL leave what the worker writes owned by the operator on
rootless Docker and rootless Podman as on a rootful runtime. On a host where
SELinux enforces, it SHALL relabel its mounts with the shared label or turn
labels off for the container only, as `sandbox.yaml` says, and SHALL stop as a
configuration error when `sandbox.yaml` says neither; it SHALL never apply a
private label to a mount. A launch failure of the runtime itself SHALL be told
apart from the task's own on each runtime.
enforced-by: tests/worker/backends/test_docker.py::test_every_runtime_leaves_what_the_worker_writes_the_operators[rootless-docker], tests/worker/backends/test_docker.py::test_every_runtime_leaves_what_the_worker_writes_the_operators[rootless-podman], tests/worker/backends/test_docker.py::test_every_runtime_leaves_what_the_worker_writes_the_operators[podman-docker-shim], tests/worker/backends/test_docker.py::test_the_runtime_says_what_it_is[podman-docker-shim], tests/worker/backends/test_docker.py::test_selinux_relabel_shares_every_mount_and_never_privatises_one, tests/worker/backends/test_docker.py::test_an_enforcing_host_nobody_configured_refuses_the_launch, tests/worker/backends/test_docker.py::test_the_refusal_stops_a_session_before_it_starts, tests/worker/backends/test_docker.py::test_sandbox_yaml_decides_selinux_only_where_it_enforces[enforcing-auto], tests/worker/backends/test_docker.py::test_podman_launch_failures_are_told_apart_by_exit_code[task], tests/worker/test_refstore_docker.py::test_a_sandboxed_worker_moves_only_its_own_branch[podman]
origin: src/kraft/worker/backends/docker.py §Runtime -- sandbox Part 2, P1: rootless podman could not write a worktree without keep-id, and podman deletes a `--rm` container's cidfile, which read every failed task as a launch failure.

## REQ sandbox-sees-only-its-own-items-results

A sandboxed launch SHALL mount, of the results folder and its item's session
folders, only files that belong to its own work item: the result file,
summary, review package and cut instruction of that item's sessions, taken
from its session rows. It SHALL NOT mount either folder itself, nor any file
of another work item, nor a path that is not an existing plain file. Every
such file SHALL be read-only except the launching session's own result file
and summary. A launch that is no session SHALL mount none.
enforced-by: tests/worker/backends/test_docker.py::test_docker_argv_mounts_only_this_session_s_result_file_read_write[repeated], tests/worker/backends/test_docker.py::test_docker_argv_mounts_only_this_session_s_result_file_read_write[trailing-slash], tests/worker/backends/test_docker.py::test_docker_argv_refuses_the_results_folder_itself, tests/worker/backends/test_docker.py::test_docker_argv_mounts_nothing_extra_for_a_plain_git_dir, tests/store/test_session_result_files.py::test_result_files_are_the_items_own_and_only_those_that_exist, tests/adapters/test_subprocess_sandbox_results.py::test_a_sandboxed_launch_mounts_only_its_own_items_results, tests/worker/backends/test_docker_results_e2e.py::test_a_sandboxed_session_sees_only_its_own_items_results[docker], tests/worker/backends/test_docker_session_files.py::test_a_session_writes_only_its_own_out_folder_and_its_item_s_docs, tests/store/test_session_result_files.py::test_result_files_lists_older_files_and_session_folders, tests/worker/backends/test_bwrap.py::test_session_only_from_kraft_home
origin: src/kraft/store/sessions.py §result_files -- Kraft-dni4n: the whole folder was mounted read-only, so a sandboxed worker on one repository could read the diffs and findings of every other work item.

## REQ sandbox-egress-is-deny-by-default-when-declared

With a sandbox `network` policy set, a sandboxed launch's only route out SHALL
be Kraft's own egress proxy, reached over a channel that is that session's
alone: the worker SHALL have no network interface but loopback. A host
outside the phase's allow list, or on its deny list, SHALL be unreachable;
deny SHALL win, an agent session SHALL use the `runtime` lists plus its
harness's own hosts (except under a Kit, whose `runtime` lists alone
apply), and a setup command the `install` lists alone. For an item
sandboxed when it was filed, its harness's hosts SHALL be those the harness
declared at filing, and a harness it was filed without SHALL add none.
Loopback, link-local, cloud metadata and the host's own addresses SHALL be
unreachable under any policy, checked on the resolved address that is then
dialled (through an upstream proxy the name is checked the same way, but the
upstream resolves it again), an IPv4 address embedded in an IPv6 one checked as well; any other
non-public address SHALL be reachable only through an allow entry naming
its host exactly. Each refused host SHALL be answered 403 and recorded once
per session as `sandbox_egress_refused`, up to a cap past which one last
event says the rest are not recorded. Where a container cannot reach a host
unix socket and the runtime reports that it runs in a VM, the channel SHALL be the daemon's loopback
mutual-TLS listener, which SHALL accept only a certificate the Kraft CA
issued that session, held by a relay the worker shares nothing with. A
launch that cannot
get its channel or its route (no channel in the process, a runtime that
could not be probed, a refused socket on a runtime reporting no VM, a relay
that did not start), and
a harness declaring `proxy_aware: false`, SHALL stop as a configuration
error, never run with open egress. A narrower policy layer SHALL NOT change
an inherited `network`.
enforced-by: tests/worker/test_egress.py::test_match[deny-wins], tests/worker/test_egress.py::test_match[wildcard-not-two-labels], tests/worker/test_egress.py::test_match[nothing-allowed], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[loopback], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[dns-rebound-to-loopback], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[link-local-v4], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[v4-mapped-metadata-address], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[the-hosts-own-address], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[metadata-name], tests/worker/test_egress.py::test_a_non_public_address_needs_an_exact_allow_entry[one-label-wildcard], tests/worker/test_egress.py::test_a_non_public_address_needs_an_exact_allow_entry[exact], tests/worker/test_egress.py::test_a_non_public_address_needs_an_exact_allow_entry[shared-address-space], tests/worker/test_egress.py::test_a_non_public_address_needs_an_exact_allow_entry[nat64-private], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[v4-compatible-loopback], tests/worker/test_egress.py::test_always_denied_addresses_even_under_an_exact_allow[6to4-loopback], tests/worker/test_egress.py::test_refusal_events_are_capped_per_session, tests/worker/test_egress.py::test_an_upstream_proxy_gets_exactly_the_one_request_that_was_checked[pipelined-request-dropped], tests/worker/test_egress.py::test_an_upstream_proxy_gets_exactly_the_one_request_that_was_checked[backslash-userinfo], tests/worker/test_egress.py::test_an_allowed_host_is_tunnelled_to_the_address_it_checked, tests/worker/test_egress.py::test_a_refusal_is_one_403_line_recorded_once_per_host, tests/worker/test_channel.py::test_a_sessions_socket_serves_the_proxy_and_records_against_its_item, tests/worker/backends/test_docker_relay.py::test_a_launch_under_network_joins_its_relay_and_mounts_the_shim, tests/worker/backends/test_docker_relay.py::test_a_network_sandbox_never_runs_without_its_relay, tests/worker/backends/test_docker_relay.py::test_the_relay_has_no_network_and_mounts_the_sockets_directory, tests/worker/backends/test_docker_relay.py::test_the_probe_picks_the_transport_and_refuses_when_it_cannot_tell[linux-native], tests/worker/backends/test_docker_relay.py::test_the_probe_picks_the_transport_and_refuses_when_it_cannot_tell[vm], tests/worker/backends/test_docker_relay.py::test_the_probe_picks_the_transport_and_refuses_when_it_cannot_tell[socket-refused-off-a-vm], tests/worker/backends/test_docker_relay.py::test_the_probe_picks_the_transport_and_refuses_when_it_cannot_tell[inconclusive], tests/worker/test_channel.py::test_closing_a_session_ends_the_tunnels_it_already_has[unix], tests/worker/test_channel.py::test_closing_a_session_ends_the_tunnels_it_already_has[tls], tests/worker/backends/test_docker_relay.py::test_the_tls_transport_joins_two_relays_through_a_volume[docker-host.docker.internal], tests/worker/backends/test_docker_relay.py::test_the_tls_transport_joins_two_relays_through_a_volume[podman-host.containers.internal], tests/worker/backends/test_docker_relay.py::test_the_tls_transport_refuses_before_the_listener_ever_started, tests/worker/test_ca.py::test_a_certificate_from_another_ca_is_refused, tests/worker/test_channel.py::test_a_session_certificate_reaches_its_own_session_over_tls[same-id-other-item], tests/worker/test_channel.py::test_a_session_certificate_reaches_its_own_session_over_tls[older-session], tests/worker/test_channel.py::test_a_certificate_naming_no_open_tls_session_gets_nothing[closed], tests/worker/test_channel.py::test_a_client_without_a_certificate_is_refused_at_the_handshake, tests/worker/backends/test_docker_relay.py::test_a_relay_that_did_not_start_is_refused_and_removed[unix-pulled], tests/worker/backends/test_docker_relay.py::test_a_relay_that_did_not_start_is_refused_and_removed[tls-pulled], tests/worker/test_backends.py::test_a_session_under_network_gets_its_route_before_it_is_wrapped[unix], tests/worker/test_backends.py::test_a_session_under_network_gets_its_route_before_it_is_wrapped[tls], tests/worker/test_backends.py::test_reattach_re_registers_a_tls_session_with_no_socket[repo], tests/worker/test_backends.py::test_network_without_a_channel_or_a_route_never_launches[channel], tests/worker/test_backends.py::test_network_without_a_channel_or_a_route_never_launches[route], tests/worker/test_backends.py::test_reattach_reopens_an_adopted_sessions_channel_from_its_row, tests/worker/test_backends.py::test_a_setup_command_under_network_uses_the_install_list_not_runtime, tests/worker/test_backends.py::test_a_setup_command_under_network_without_a_channel_or_route_never_runs[channel], tests/adapters/test_agent_sandbox.py::test_a_proxy_unaware_harness_under_network_is_refused_before_launch, tests/test_policy_sandbox_network.py::test_a_narrower_layer_cannot_change_inherited_network[loosened], tests/worker/test_egress_docker.py::test_a_worker_under_network_has_loopback_and_no_route_out[docker-probed], tests/worker/test_egress_docker.py::test_a_worker_under_network_has_loopback_and_no_route_out[docker-forced-tls], tests/worker/test_egress_docker.py::test_a_worker_under_network_has_loopback_and_no_route_out[podman-probed], tests/worker/test_egress_docker.py::test_a_worker_under_network_has_loopback_and_no_route_out[podman-forced-tls], tests/worker/test_egress_docker.py::test_a_worker_under_network_reaches_only_its_allowed_hosts[docker-probed], tests/worker/test_egress_docker.py::test_a_worker_under_network_reaches_only_its_allowed_hosts[docker-forced-tls], tests/worker/test_egress_docker.py::test_a_worker_under_network_reaches_only_its_allowed_hosts[podman-probed], tests/worker/test_egress_docker.py::test_a_worker_under_network_reaches_only_its_allowed_hosts[podman-forced-tls], tests/worker/test_backends.py::test_a_launch_under_a_kit_gets_its_lists_without_the_harness_hosts, tests/worker/test_gates_bwrap.py::test_os_worker_is_fenced, tests/adapters/test_agent_sandbox.py::test_a_named_credential_is_launched_as_its_harness_declares_it[as-filed], tests/adapters/test_agent_sandbox.py::test_a_named_credential_is_launched_as_its_harness_declares_it[harness-filed-without], tests/executor/test_entry.py::test_a_sandboxed_item_freezes_its_harness_hosts_and_env_names_at_filing[sandboxed]
origin: src/kraft/worker/egress.py §EgressProxy.resolve_and_check -- sandbox Part 2, P4: a sandboxed worker sat on docker's default bridge with open egress, able to send the worktree and any credential it held anywhere, and on a cloud VM to reach the metadata address (169.254.169.254) for the VM's role credentials.

## REQ sandbox-callbacks-are-scoped-to-their-session

A request to host `kraft` through a sandboxed session's channel SHALL act as
that session, as the channel says (its socket, or the certificate its relay
presented), never as any header or credential the worker sent, and SHALL be
served by the daemon itself, never forwarded. It SHALL reach only the worker
API's allowlist, and only for that session's own work item: its progress and
retry, replies on its own item's threads, its own permission asks, and reads
of its own item. Anything else SHALL be answered 403 and recorded like a
refused host. A sandboxed session's permission hook SHALL be answered by the
same gate as a host hook, fail-closed exactly when the session's own policy
says so, never when its caller does. Its MCP endpoint (`http://kraft/mcp`)
SHALL serve the permission tool alone, asking that gate as the channel's
session.
enforced-by: tests/worker/test_session_mcp.py::test_a_permission_ask_reaches_the_gate_as_the_channel_session_alone, tests/worker/test_egress_worker_api.py::test_the_mcp_endpoint_takes_only_its_transport_methods, tests/worker/test_callback.py::test_an_item_route_is_allowed_for_the_session_own_item_only[/api/work-items/{}/progress], tests/worker/test_callback.py::test_an_item_route_is_allowed_for_the_session_own_item_only[/api/work-items/{}/retry], tests/worker/test_callback.py::test_a_session_route_is_allowed_for_the_session_itself_only[/api/worker-sessions/{}/permission-hook], tests/worker/test_callback.py::test_a_reply_is_allowed_only_on_a_thread_of_the_session_own_item[another-item], tests/worker/test_callback.py::test_anything_else_is_refused[POST-/api/work-items/w-own/skip], tests/worker/test_egress_worker_api.py::test_a_verb_is_its_api_call_made_as_the_channel_session[progress], tests/worker/test_egress_worker_api.py::test_a_verb_is_its_api_call_made_as_the_channel_session[hook], tests/worker/test_egress_worker_api.py::test_another_item_is_refused_and_recorded[another-item-thread], tests/worker/test_egress_worker_api.py::test_another_item_is_refused_and_recorded[another-item-act], tests/worker/test_egress_worker_api.py::test_what_is_not_a_worker_verb_is_refused_and_recorded[the-api-itself], tests/worker/test_egress_worker_api.py::test_a_tunnel_to_kraft_is_refused, tests/worker/test_channel.py::test_a_worker_api_call_acts_as_the_session_whose_socket_it_came_in_on, tests/api/test_permission_hook_endpoint.py::test_a_sandboxed_hook_reaches_the_gate_through_the_worker_api, tests/api/test_permission_hook_endpoint.py::test_fail_closed_comes_from_the_session_not_the_caller[allowlist-fails-closed], tests/worker/test_callbacks_docker.py::test_kraft_item_progress_in_the_container_reports_for_its_own_item[docker-probed], tests/worker/test_callbacks_docker.py::test_kraft_item_progress_in_the_container_reports_for_its_own_item[podman-probed], tests/worker/test_callbacks_docker.py::test_a_codex_hook_in_the_container_is_denied_by_the_daemon[podman-probed], tests/worker/test_callbacks_docker.py::test_a_reply_on_another_items_thread_is_refused[docker-probed], tests/worker/test_callbacks_docker.py::test_a_reply_on_another_items_thread_is_refused[podman-probed], tests/worker/test_gates_bwrap.py::test_os_worker_is_fenced
origin: src/kraft/worker/callback.py §allowed -- sandbox Part 2, P5: a sandboxed worker had no route back to Kraft at all, so a hooked harness was refused and `kraft item progress` failed; the channel that gives it one must not hand it the daemon's authority over every other item.

## REQ sandbox-credentials-never-enter-the-container

A credential a sandbox policy lists under `credentials` SHALL reach its
container only as its sentinel: never in the container's environment, argv,
mounts or the docker client's environment, never in an event, a log or the
session's row. Only the daemon's egress proxy SHALL hold the value, and it
SHALL put it only into the declared header, replacing every instance, on a
request to a host the session's phase allows by name, over TLS the proxy
terminates with a Kraft CA leaf for exactly that host and re-establishes to
the real host, verified against the daemon's own roots and never the Kraft
CA. A request that does not carry the sentinel in every instance of that
header, names another host, or reaches a daemon with no value SHALL be
answered 403 and recorded, and SHALL NOT reach the host. A credential SHALL
need `network:`, a repository's own credential its host allowed by name, and
a narrower layer SHALL NOT change inherited credentials. A credential scoped
to a phase SHALL have neither its sentinel nor an inject rule in a launch of
another phase, and a bound credential's value SHALL come from the daemon's
environment under its bound name (`source`) only. After a restart a
session's values SHALL be read as its launch read them, or refused, never
guessed.
enforced-by: tests/worker/test_credentials_docker.py::test_a_managed_key_reaches_only_the_host_and_never_the_container[docker-probed], tests/worker/test_credentials_docker.py::test_a_managed_key_reaches_only_the_host_and_never_the_container[podman-probed], tests/worker/test_backends.py::test_a_managed_credentials_value_reaches_only_the_sessions_proxy, tests/executor/test_setup_in_sandbox.py::test_a_managed_credential_reaches_a_sandboxed_command_as_its_sentinel[subprocess-task], tests/executor/test_setup_in_sandbox.py::test_a_managed_credential_reaches_a_sandboxed_command_as_its_sentinel[test-scope], tests/worker/backends/test_docker.py::test_a_managed_credential_crosses_as_its_sentinel_and_nothing_else, tests/executor/test_setup_in_sandbox.py::test_a_setup_commands_managed_credentials_cross_as_sentinels, tests/worker/test_inject.py::test_the_sentinel_is_swapped_for_the_real_value_on_every_request, tests/worker/test_inject.py::test_a_request_not_carrying_the_sentinel_never_reaches_the_host[own-key], tests/worker/test_inject.py::test_a_request_not_carrying_the_sentinel_never_reaches_the_host[no-sentinel], tests/worker/test_inject.py::test_a_request_not_carrying_the_sentinel_never_reaches_the_host[no-value-in-the-daemon], tests/worker/test_inject.py::test_a_request_not_carrying_the_sentinel_never_reaches_the_host[host-other], tests/worker/test_inject.py::test_the_workers_tls_must_name_the_connect_host[another-name], tests/worker/test_inject.py::test_a_host_no_rule_applies_to_is_a_blind_tunnel[host-only-by-wildcard], tests/worker/test_inject.py::test_a_plain_http_request_to_an_inject_host_is_refused, tests/worker/test_inject.py::test_the_real_host_is_verified_and_never_by_the_kraft_ca, tests/worker/backends/test_docker_forward.py::test_a_managed_credential_puts_the_kraft_ca_in_a_bundle_of_its_own[no-extra-ca], tests/worker/test_backends.py::test_reattach_re_registers_a_tls_session_with_no_socket[repo-env], tests/worker/test_backends.py::test_reattach_re_registers_a_tls_session_with_no_socket[repo-gone], tests/test_policy_sandbox_credentials.py::test_a_credential_is_checked_at_load[no-network], tests/test_policy_sandbox_credentials.py::test_a_credential_is_checked_at_load[only-a-wildcard], tests/test_policy_sandbox_credentials.py::test_a_narrower_layer_cannot_change_inherited_credentials[dropped-one], tests/cli/test_doctor_credentials.py::test_doctor_lists_a_sandboxs_proxy_managed_credentials[no-value], tests/test_policy_sandbox_credentials.py::test_a_phased_credential_needs_its_host_allowed_in_each_phase, tests/executor/test_setup_in_sandbox.py::test_a_runtime_only_credential_is_absent_from_the_setup_command, tests/worker/test_backends.py::test_an_install_only_credential_is_absent_from_an_agent_session, tests/worker/test_inject.py::test_a_bound_credential_reads_the_daemon_env_under_its_source_alone, tests/worker/test_backends.py::test_reattach_reads_a_bound_credential_under_its_source, tests/cli/test_doctor_credentials.py::test_doctor_lists_a_sandboxs_proxy_managed_credentials[bound-under-env-only], tests/worker/test_backends.py::test_a_bound_credentials_source_is_absent_from_an_agent_session[forwarded], tests/executor/test_setup_in_sandbox.py::test_a_bound_credentials_source_is_absent_from_the_setup_command[forwarded]
origin: src/kraft/worker/inject.py §terminate -- sandbox Part 2, P6: a sandboxed agent needs its API key to work, and handing the real key to the container gave every process and tool in it a credential it could copy anywhere its network reached.

## REQ sandbox-kit-runs-only-what-kraft-enforces

A `kind: kit` sandbox SHALL run only a Kit pinned by digest whose descriptor
strict-decodes. A required capability Kraft does not enforce, or a form of
one it does not, SHALL stop the item naming it before anything launches
(`needs_human` from the walk, `config_error` from dispatch); an optional one
SHALL be skipped and recorded. The launch's network, credentials and
resources SHALL be the Kit's alone: no local field, no harness host added.
enforced-by: tests/test_policy_sandbox_kit.py::test_a_kit_is_pinned_by_digest[tag-only], tests/test_policy_sandbox_kit.py::test_a_kit_is_pinned_by_digest[no-digest], tests/test_policy_sandbox_kit.py::test_a_kit_sandbox_takes_no_local_fields[image], tests/test_policy_sandbox_kit.py::test_a_kit_sandbox_takes_no_local_fields[network], tests/test_policy_sandbox_kit.py::test_a_kit_sandbox_takes_no_local_fields[resources], tests/test_policy_sandbox_kit.py::test_a_kit_sandbox_takes_no_local_fields[credentials], tests/test_policy_sandbox_kit.py::test_a_narrower_layer_cannot_change_the_kit[digest], tests/worker/test_kit.py::test_a_descriptor_decodes_strictly[unknown-key-in-a-claimed-config], tests/worker/test_kit.py::test_what_kraft_does_not_enforce_is_refused_by_name[lifecycle], tests/worker/test_kit.py::test_what_kraft_does_not_enforce_is_refused_by_name[oauth-only], tests/worker/test_kit.py::test_what_kraft_does_not_enforce_is_refused_by_name[gpu], tests/worker/test_kit.py::test_what_kraft_does_not_enforce_is_refused_by_name[no-network-policy], tests/worker/test_kit.py::test_an_optional_capability_kraft_does_not_enforce_is_skipped_and_recorded, tests/executor/test_dispatch_sandbox_kit.py::test_a_fresh_kit_item_gets_past_the_walk, tests/executor/test_dispatch_sandbox_kit.py::test_a_kit_that_cannot_be_used_stops_the_item[walk-needs-human-refused-type], tests/executor/test_dispatch_sandbox_kit.py::test_a_kit_that_cannot_be_used_stops_the_item[dispatch-config-error-refused-type], tests/executor/test_dispatch_sandbox_kit.py::test_a_kit_that_cannot_be_used_stops_the_item[walk-needs-human-fetch-failed], tests/executor/test_dispatch_sandbox_kit.py::test_a_caller_outside_the_walk_and_dispatch_with_no_cached_kit_stops, tests/executor/test_dispatch_sandbox_kit.py::test_the_resolution_is_recorded_once_per_item_and_digest, tests/worker/test_backends.py::test_a_launch_under_a_kit_gets_its_lists_without_the_harness_hosts, tests/worker/test_kit_docker.py::test_a_kit_runs_from_its_digest_with_its_surface_alone[docker-probed], tests/worker/test_kit_docker.py::test_a_kit_runs_from_its_digest_with_its_surface_alone[podman-probed]
origin: src/kraft/worker/kit.py §claims -- sandbox Part 2, P7: a sandbox Kit declares what its workload may reach; a runtime that silently skipped a capability it could not enforce would run the Kit with less confinement than its surface promises.

## REQ sandbox-limits-never-silently-drop

A resource limit a sandbox policy sets (`resources.cpu`, `memory`, `pids`)
SHALL be applied to every sandboxed launch, the setup command's included, or
that launch SHALL be refused as a configuration error naming the limit and the
missing cgroup support, before anything runs; a narrower policy layer SHALL NOT
change or drop one. A memory limit SHALL bound swap too wherever the runtime
can. The default pids limit applies only where the runtime can enforce it. A
session the runtime reports its memory limit killed SHALL be recorded as
`sandbox_oom_killed` and SHALL stop for a person naming the limit, never
enter a fix loop; an exit code alone SHALL NOT count as such a kill. Exit 137
from a container that ran under a memory limit, which Kraft did not stop
itself, and which the runtime never flagged SHALL count as an unconfirmed kill:
recorded and stopped the same way, the event and the stop saying the runtime
did not confirm it, because Docker on cgroup v2 can drop its OOM flag
altogether (moby#41929). A runtime
that does not say which limits it enforces SHALL be taken to enforce none.
enforced-by: tests/worker/backends/test_docker_resources.py::test_a_requested_limit_the_runtime_cannot_enforce_refuses_the_launch[cpu], tests/worker/backends/test_docker_resources.py::test_a_requested_limit_the_runtime_cannot_enforce_refuses_the_launch[memory], tests/worker/backends/test_docker_resources.py::test_a_requested_limit_the_runtime_cannot_enforce_refuses_the_launch[pids], tests/worker/backends/test_docker_resources.py::test_the_refusal_stops_a_session_before_it_starts_and_fails_doctor, tests/worker/backends/test_docker_resources.py::test_each_runtime_gets_the_limits_it_can_enforce[docker], tests/worker/backends/test_docker_resources.py::test_each_runtime_gets_the_limits_it_can_enforce[rootless-docker-no-swap], tests/worker/backends/test_docker_resources.py::test_the_default_pids_limit_applies_only_where_it_can[enforced], tests/worker/backends/test_docker_resources.py::test_the_default_pids_limit_applies_only_where_it_can[unsupported-dropped], tests/worker/backends/test_docker_resources.py::test_the_runtime_says_what_it_can_enforce[rootless-podman-v1], tests/worker/backends/test_docker_resources.py::test_the_runtime_says_what_it_can_enforce[docker-no-swap-no-pids], tests/worker/backends/test_docker_resources.py::test_an_oom_kill_is_read_off_the_runtime_never_the_exit_code[killed-32m], tests/worker/backends/test_docker_resources.py::test_a_sigkilled_limited_container_gets_a_moment_for_its_oom_flag[never-flagged-is-unconfirmed], tests/worker/backends/test_docker_resources.py::test_a_sigkilled_limited_container_gets_a_moment_for_its_oom_flag[no-limit], tests/worker/backends/test_docker_resources.py::test_a_named_container_outlives_its_exit_and_an_unnamed_one_does_not, tests/test_policy_sandbox_resources.py::test_a_narrower_layer_cannot_change_inherited_resources[loosened], tests/test_policy_sandbox_resources.py::test_a_narrower_layer_cannot_change_inherited_resources[dropped-all], tests/adapters/test_subprocess.py::test_a_session_its_memory_limit_killed_stops_naming_the_limit[oom-killed], tests/adapters/test_subprocess.py::test_a_session_its_memory_limit_killed_stops_naming_the_limit[exit-137-without-a-limit], tests/adapters/test_subprocess.py::test_a_session_its_memory_limit_killed_stops_naming_the_limit[unconfirmed], tests/worker/test_reattach_oom.py::test_a_session_found_dead_after_its_limit_killed_it_stops_naming_the_limit, tests/worker/test_reattach_oom.py::test_an_adopted_session_its_limit_killed_stops_naming_the_limit[confirmed], tests/worker/test_reattach_oom.py::test_an_adopted_session_its_limit_killed_stops_naming_the_limit[unconfirmed], tests/worker/test_reattach_oom.py::test_an_adopted_session_its_limit_killed_stops_naming_the_limit[kraft-stopped-it], tests/executor/test_setup_in_sandbox.py::test_a_setup_command_runs_under_the_limits_and_names_the_one_that_killed_it[oom-killed], tests/executor/test_stops.py::test_a_line_kraft_appended_after_the_output_is_the_cause, tests/worker/test_limits_docker.py::test_a_memory_hog_is_killed_by_its_limit_and_recorded[docker], tests/worker/test_limits_docker.py::test_a_memory_hog_is_killed_by_its_limit_and_recorded[podman], tests/worker/backends/test_docker_resources.py::test_an_inconclusive_runtime_refuses_a_limit_and_is_asked_again[expiry], tests/worker/backends/test_docker_resources.py::test_podmans_oom_file_is_its_word_on_cgroup_v1[podman], tests/adapters/test_subprocess.py::test_an_oom_kill_overrides_only_a_session_without_a_result[unknown], tests/test_policy_sandbox_resources.py::test_a_sandbox_without_resources_dumps_as_it_always_did, tests/worker/test_limits_docker.py::test_a_pids_limit_bites[docker-bites], tests/worker/test_limits_docker.py::test_a_pids_limit_bites[podman-bites]
origin: src/kraft/worker/backends/docker.py §Runtime.limit_args -- sandbox Part 2, P2: docker drops a limit whose cgroup controller is missing with only a warning (and rootless podman on cgroup v1 ignores them all), and `--rm` removed the container before anything could ask whether its memory limit killed it.

## REQ policy-tool-lists-hold-tool-names

A policy's `allowed_tools` and `deny_tools` SHALL hold only tool names the
permission gate can match exactly: a bare tool or one exact MCP tool. A scoped
rule, a glob or a whole MCP server SHALL be refused wherever policy loads,
naming the field and the name to write instead. A snapshot frozen before the
refusal SHALL still read, and its launch SHALL stop naming the field.
enforced-by: tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[instance-maxima], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[repository-policy-allowed], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[repository-policy-denied], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[repository-entry-denied], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[template-allowed], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[template-denied], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[retry-override-allowed], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[retry-override-denied], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[work-item-allowed], tests/test_policy_tool_names.py::test_every_policy_door_refuses_a_rule_naming_the_field[work-item-denied], tests/test_policy_tool_names.py::test_a_tool_list_holds_only_names_the_gate_can_match[allowed_tools-scoped-rule], tests/test_policy_tool_names.py::test_a_tool_list_holds_only_names_the_gate_can_match[allowed_tools-mcp-glob], tests/test_policy_tool_names.py::test_a_tool_list_holds_only_names_the_gate_can_match[allowed_tools-mcp-server-rule], tests/test_policy_tool_names.py::test_a_tool_list_holds_only_names_the_gate_can_match[allowed_tools-mcp-tool], tests/test_policy_tool_names.py::test_a_snapshot_frozen_with_a_rule_still_renders_on_the_board, tests/executor/test_policy_enforcement.py::test_a_rule_frozen_into_a_snapshot_stops_its_launch_naming_the_field[allowed_tools], tests/executor/test_policy_enforcement.py::test_a_rule_frozen_into_a_snapshot_stops_its_launch_naming_the_field[deny_tools]
origin: src/kraft/policy.py §_tool_names -- Kraft-9i6xy: the gate (`sessions.permission_request`) compares names exactly and the harness restricts only bare tools, so a rule bounded nothing it claimed to; the ruling was to refuse rule syntax at load rather than teach the gate the CLI's rule matching.

## REQ repository-policy-cannot-relax-instance-safety

Repository policy overrides SHALL only tighten inherited safety ceilings and
SHALL remain effective for every chain and task that runs in that repository.
enforced-by: tests/api/test_repository_policy.py::test_a_repository_policy_cannot_relax_the_instance, tests/api/test_repository_policy.py::test_a_repository_policy_the_instance_refuses_is_a_422_at_intake[/api/work-items], tests/api/test_repository_policy.py::test_a_repository_policy_the_instance_refuses_is_a_422_at_intake[/api/triggers], tests/api/test_repository_policy.py::test_every_item_filed_in_a_repository_is_bound_by_its_policy, tests/api/test_repository_policy.py::test_an_unreadable_repos_yaml_refuses_rather_than_drops_the_layer, tests/test_intake_poller.py::test_an_auto_intaken_item_is_bound_by_its_repositorys_policy[deny-tools], tests/test_triggers.py::test_a_triggered_item_is_bound_by_its_repositorys_policy[deny-tools], tests/api/test_repository_policy.py::test_a_workspace_item_binds_each_repository_by_its_own_layer_and_the_checkout_by_all, tests/api/test_repository_policy.py::test_a_member_policy_the_instance_refuses_refuses_the_workspace_item, tests/api/test_repository_policy.py::test_a_filed_workspace_item_freezes_each_repositorys_policy, tests/test_policy.py::test_the_meet_of_repository_layers_is_the_tightest_of_each_field, tests/templates/test_workspace_fanout.py::test_each_repository_binds_its_own_task_and_the_checkout_binds_all, tests/executor/test_policy_enforcement.py::test_an_escalation_turn_launches_under_its_nodes_policy[manual], tests/executor/test_policy_enforcement.py::test_an_escalation_turn_launches_under_its_nodes_policy[auto], tests/executor/test_policy_enforcement.py::test_an_escalation_turn_its_nodes_policy_refuses_never_launches[token-budget-spent]
origin: src/kraft/api/deps.py §item_policy -- the repository layer is the entry's `policy:` block with its own `deny_tools`/`sandbox` folded in (`RepoEntry.repository_override`), layered onto the instance policy by every intake door and frozen into the item's snapshot at materialization.

## REQ repositories-workspaces-and-areas-are-distinct

The system SHALL distinguish an independent repository, a workspace that
combines repositories, and a path-scoped area within one repository. An area
SHALL NOT be treated as an independent repository or forge target.
enforced-by: tests/templates/test_environment.py::test_area_has_no_forge_field_to_declare, tests/templates/test_materialization.py::test_the_design_documents_repos_yaml_is_what_the_daemon_reads, tests/test_config_repos.py::test_load_repos_rejects_an_entry[an-area-naming-a-forge], tests/test_config_repos.py::test_a_top_level_repositories_key_fails_loudly
origin: src/kraft/config.py -- `repos.yaml` keeps the three in separate sections (the `repos:` list, `workspaces:` beside it naming entries by `id`, `areas:` only inside an entry), read by `load_repos`/`load_workspaces` into the one repository model, `RepoEntry`, so the distinction holds at the file boundary and not only in the types.

## REQ workspace-declares-root-and-members

A workspace SHALL declare its root repository and each member repository with
the path where it is mounted in that root.
enforced-by: tests/templates/test_environment.py::test_workspace_declares_root_and_members, tests/test_config_repos.py::test_a_workspace_is_read_from_repos_yaml_by_repository_id, tests/test_config_repos.py::test_a_workspace_that_cannot_assemble_is_refused_at_load[an-unknown-root], tests/test_config_repos.py::test_a_workspace_that_cannot_assemble_is_refused_at_load[an-unknown-member-repository], tests/api/test_repos_workspaces.py::test_connecting_a_workspace_declares_it_with_its_submodules_as_members[own-name], tests/api/test_repos_workspaces.py::test_disconnecting_a_repository_a_workspace_mounts_is_refused
origin: src/kraft/config.py §load_workspaces -- both ends of every declaration are resolved when the file is read; a root or member naming no declared repository assembles an empty checkout at run time, hours after the typo.

## REQ workspace-members-are-not-nested

A workspace SHALL NOT declare a member whose mount path is inside another
member's, or is another member's. Loading `workspaces:` and filing a work item
against such a workspace SHALL be refused, naming the nested member and the
member that encloses it, or the two members sharing the mount.
enforced-by: tests/test_config_repos.py::test_a_workspace_that_cannot_assemble_is_refused_at_load[a-member-nested-inside-another], tests/test_config_repos.py::test_a_workspace_that_cannot_assemble_is_refused_at_load[two-members-at-one-mount], tests/api/test_workspace_intake.py::test_a_workspace_nesting_one_member_inside_another_is_a_422, tests/test_config_repos.py::test_a_workspace_is_read_from_repos_yaml_by_repository_id
origin: src/kraft/templates/environment.py §Workspace -- the root's `git submodule update` cannot reach a submodule inside a submodule, so a nested member failed only when its checkout was assembled (Kraft-z0wzd, option A). Supporting nesting is Kraft-37gnq. Two members at one mount cannot both be checked out there (Kraft-rx4n5).

## REQ work-item-target-selection-is-immutable

This requirement governs **selection at intake**; the run-time immutability of
what was selected is `work-item-target-is-typed-and-immutable`.

A work item MAY target one repository, selected members of a workspace, or a
workspace root and its members. The selected targets and root-pointer policy
SHALL be captured when the work item is materialized.
enforced-by: tests/templates/test_materialization.py::test_the_target_selection_survives_serialization, tests/templates/test_materialization.py::test_materialization_freezes_chain_policy_and_target, tests/api/test_workspace_intake.py::test_a_workspace_intake_freezes_its_selected_members_and_pointer_policy[the-workspace-default], tests/api/test_workspace_intake.py::test_a_workspace_selection_that_cannot_assemble_is_a_422[a-member-it-does-not-mount], tests/api/test_workspace_intake.py::test_a_workspace_is_filed_only_against_its_own_root

## REQ workspace-root-pointer-update-is-explicit

A workspace SHALL declare a default policy for submodule-pointer updates. A
work item MAY choose an allowed pointer-update policy for its selected target.
enforced-by: tests/api/test_workspace_intake.py::test_a_workspace_intake_freezes_its_selected_members_and_pointer_policy[the-workspace-default], tests/api/test_workspace_intake.py::test_a_workspace_intake_freezes_its_selected_members_and_pointer_policy[the-item-chooses], frontend/src/ng/board/draft/draftBody.test.ts::draftBody

## REQ workspace-root-pointer-update-defaults-to-ignore

The default workspace root-pointer policy SHALL leave the root repository
unchanged.
enforced-by: tests/templates/test_workspace_publication.py::test_the_default_root_pointer_policy_leaves_the_root_unchanged[workspace], tests/templates/test_workspace_publication.py::test_the_default_root_pointer_policy_leaves_the_root_unchanged[filed-before-workspaces-skip], tests/api/test_repos_workspaces.py::test_connecting_a_workspace_declares_it_with_its_submodules_as_members[own-name], tests/adapters/forge/test_run_chain.py::test_the_shape_that_broke_on_9d0ab38ff3c9439b90506df0f6966660

## REQ workspace-pointer-bump-prefers-direct-push

When a selected root-pointer policy requests a bump without root source
changes, the system SHALL commit and push the pointer update directly to the
workspace root when permitted.
enforced-by: tests/templates/test_workspace_publication.py::test_child_merge_precedes_workspace_pointer_update[workspace], tests/templates/test_workspace_publication.py::test_child_merge_precedes_workspace_pointer_update[filed-before-workspaces]

## REQ workspace-pointer-bump-falls-back-to-merge-request

When the system cannot push a requested root-pointer bump directly, it SHALL
create a merge request for the pointer update instead.
enforced-by: tests/templates/test_workspace_publication.py::test_pointer_bump_falls_back_to_merge_request_when_push_is_denied, tests/templates/test_workspace_publication.py::test_a_fallback_pointer_merge_request_is_followed_to_its_merge

## REQ workspace-root-code-change-gets-a-root-merge-request

When a workspace work item changes source in the root repository, the system
SHALL create a merge request for that repository. Pointer-only root changes
SHALL instead follow the selected root-pointer policy.
enforced-by: tests/adapters/forge/test_run_chain.py::test_run_task_opens_a_merge_request_per_repo_deepest_first[bump], tests/adapters/forge/test_run_chain.py::test_run_task_opens_a_merge_request_per_repo_deepest_first[ignore], tests/adapters/forge/test_run_chain.py::test_root_with_no_changes_of_its_own_never_opens_a_merge_request

## REQ workspace-tasks-have-an-assembled-checkout

A workspace-targeted work item SHALL provide tasks an assembled checkout that
contains its selected member repositories at their declared paths.
enforced-by: tests/test_builtins.py::test_a_workspace_item_assembles_its_selected_members_each_on_the_items_branch, tests/test_builtins.py::test_ensure_worktree_never_runs_a_blanket_submodule_init, tests/templates/test_workspace_fanout.py::test_a_task_opting_in_runs_once_per_selected_repository_and_others_once

## REQ task-may-explicitly-fan-out-by-repository

A task MAY explicitly run once for each repository selected by a work item.
Tasks that do not opt in SHALL run in the work item's ordinary execution
context.
enforced-by: tests/templates/test_workspace_fanout.py::test_a_task_opting_in_runs_once_per_selected_repository_and_others_once, tests/templates/test_workspace_fanout.py::test_a_fanned_out_task_fails_when_any_repository_fails, tests/templates/test_workspace_fanout.py::test_a_fanned_out_run_reads_its_own_repositorys_entry

## REQ repository-area-can-declare-setup-and-test-scopes

A repository area MAY declare its setup requirements and test scopes. Area
test scopes SHALL use the same selection and result semantics as repository
test scopes.
enforced-by: tests/test_config_repos.py::test_load_repos_reads_an_entry[keeps-an-area-as-written], tests/test_config_repos.py::test_load_repos_rejects_an_entry[an-area-covering-no-path], tests/templates/test_workspace_fanout.py::test_a_changed_path_in_an_area_runs_its_setup_then_its_scope

## REQ selected-test-scope-activates-its-area-setup

Before running a selected test scope belonging to an area, the system SHALL
apply that area's setup requirements.
enforced-by: tests/templates/test_workspace_fanout.py::test_a_changed_path_in_an_area_runs_its_setup_then_its_scope

## REQ unexpected-area-changes-are-tested

When changed paths select a test scope from an area not chosen at intake, the
system SHALL still apply that area's setup requirements and run the scope.
enforced-by: tests/templates/test_workspace_fanout.py::test_a_changed_path_in_an_area_runs_its_setup_then_its_scope

## REQ work-item-target-is-typed-and-immutable

A work item SHALL select either one repository or a workspace target. A
workspace target MAY select member repositories and its root repository. The
selected targets, mount paths, base revisions, effective repository and area
policy, and root-pointer policy SHALL remain unchanged for that work item.
enforced-by: tests/templates/test_materialization.py::test_the_target_selection_survives_serialization, tests/templates/test_materialization.py::test_a_materialized_chain_cannot_be_changed_while_the_item_executes, tests/templates/test_environment.py::test_workspace_target_captures_selected_members, tests/templates/test_environment.py::test_a_workspace_target_mounts_exactly_its_selected_members, tests/api/test_repository_policy.py::test_a_filed_workspace_item_freezes_each_repositorys_policy

## REQ selected-repositories-get-corresponding-branches

The system SHALL create a corresponding work-item branch in every selected
repository. The branches MAY share one work-item branch name because each
repository has its own branch namespace.
enforced-by: tests/test_builtins.py::test_a_workspace_item_assembles_its_selected_members_each_on_the_items_branch

## REQ changed-child-repositories-get-separate-merge-requests

When publishing a workspace work item, the system SHALL create one draft merge
request for each changed child repository.
enforced-by: tests/adapters/forge/test_run_chain.py::test_run_task_opens_a_merge_request_per_repo_deepest_first[bump], tests/adapters/forge/test_run_chain.py::test_root_with_no_changes_of_its_own_never_opens_a_merge_request, tests/adapters/forge/test_run_chain.py::test_a_member_changed_without_being_selected_stops_publication, tests/templates/test_workspace_publication.py::test_an_untouched_selected_member_gets_no_merge_request_and_the_item_completes

## REQ draft-merge-request-enables-external-checks

The system MAY create a draft merge request before final-gate approval so CI
and automated merge-request review can run. A draft merge request SHALL NOT be
marked ready or merged before that approval.
enforced-by: tests/templates/test_publication_chain_order.py::test_nothing_readies_or_merges_before_the_final_gate[node-task-mr.mark_ready], tests/templates/test_publication_chain_order.py::test_nothing_readies_or_merges_before_the_final_gate[node-task-mr.merge], tests/templates/test_publication_chain_order.py::test_nothing_readies_or_merges_before_the_final_gate[fix-loop-mr.merge], tests/templates/test_publication_chain_order.py::test_nothing_readies_or_merges_before_the_final_gate[task-on-failure-mr.mark_ready]

## REQ default-chain-verification-does-not-rerun-the-implementer

The default chain SHALL run its implementing agent in an execution node with no
fix loop, and SHALL repair a failing test or a failing review in the
verification node after it, whose fix loop re-runs the tests and the review
and SHALL NOT re-run the implementing agent.
enforced-by: tests/executor/test_default_chain.py::test_a_verification_failure_reruns_the_tests_and_review_not_the_implementer[tests-red], tests/executor/test_default_chain.py::test_a_verification_failure_reruns_the_tests_and_review_not_the_implementer[review-red], tests/executor/test_seeded_failure_walk.py::test_a_failing_review_walks_verifications_own_fix_loop_never_the_implementer, tests/templates/test_library.py::test_the_design_chain_implements_then_verifies_then_briefs_before_the_draft
origin: config/library.yaml -- `fix-loop-remeasures-the-whole-node` reruns a node from its first step, so on the merged `implementation` node every test failure re-ran the implementer; splitting the node makes a repair re-run only the tests and the review. The walks use the seed's own changed-test-scope `builtin`, which `walk._IN_PROCESS_KINDS` had counted as Kraft's own code: every red test stopped with "reinstall and restart" instead of opening the fix loop.

## REQ default-chain-reviews-only-green-tests

The default chain's in-loop code review SHALL run only after the
changed-test-scope verification in the same node has passed.
enforced-by: tests/executor/test_default_chain.py::test_a_verification_failure_reruns_the_tests_and_review_not_the_implementer[tests-red], tests/executor/test_seeded_failure_walk.py::test_a_failing_review_walks_verifications_own_fix_loop_never_the_implementer
origin: config/library.yaml -- the review is the verification node's second step, and a step group stops at its first failure (`exec-node-orders-concurrent-task-groups`), so no new mechanism is needed.

## REQ pre-draft-gate-shows-a-work-brief

The default chain's pre-draft gate SHALL show a work brief written by the
execution node before it. The brief SHALL say what was asked, what changed,
what was verified, and that approving opens a draft merge request and starts
CI. It SHALL say what the review found and what was done about it, what was
deliberately left out, and what its author is unsure about, each only when
there is something to say. It SHALL NOT contain the diff.
enforced-by: tests/executor/test_default_chain.py::test_the_pre_draft_gate_shows_the_work_brief_the_node_before_it_wrote, tests/templates/test_library.py::test_the_design_chain_implements_then_verifies_then_briefs_before_the_draft, tests/skills/test_work_brief.py::test_the_skill_says_what_approving_does, tests/skills/test_work_brief.py::test_the_skill_asks_for_each_section_the_gate_needs[asked], tests/skills/test_work_brief.py::test_the_skill_asks_for_each_section_the_gate_needs[changed], tests/skills/test_work_brief.py::test_the_skill_asks_for_each_section_the_gate_needs[verified], tests/skills/test_work_brief.py::test_the_skill_asks_for_each_section_the_gate_needs[reviewed], tests/skills/test_work_brief.py::test_the_skill_asks_for_each_section_the_gate_needs[left-out], tests/skills/test_work_brief.py::test_the_skill_asks_for_each_section_the_gate_needs[unsure], tests/skills/test_work_brief.py::test_the_skill_leaves_out_the_diff_and_the_final_review_brief
origin: src/kraft/skills/work-brief/SKILL.md -- Omid's decision. The artifact kind is `work_brief`, not `work_summary`, because an older item's document is `.engineering/<kind>s/<id>.md` (`item_paths.legacy_document_name`), which pluralises naively. The brief is its own execution node, not a last step of `verification`, because a node either wholly produces one kind or declares none (`TemplateLibrary.resolve_chain`).

## REQ work-brief-method-omits-what-was-not-found

The work-brief method SHALL instruct its author to give no section and no line
to something it looked for and did not find.
enforced-by: tests/skills/test_work_brief.py::test_the_skill_carries_the_wording_its_briefs_were_tested_with[omits-what-was-not-found]
origin: src/kraft/skills/work-brief/SKILL.md

## REQ work-brief-method-names-a-check-that-did-not-run

The work-brief method SHALL instruct its author to name, under what was
verified, each check that did not run in the last round.
enforced-by: tests/skills/test_work_brief.py::test_the_skill_carries_the_wording_its_briefs_were_tested_with[names-a-check-not-run]
origin: src/kraft/skills/work-brief/SKILL.md

## REQ default-chain-describes-the-merge-request-before-opening-it

The default chain SHALL write the merge request's title, labels and description
in an execution node before the one that opens the draft, and SHALL
open the draft with them.
enforced-by: tests/api/test_default_chain_walk.py::test_approving_every_gate_through_the_api_walks_the_default_chain_to_post_merge_ci, tests/templates/test_library.py::test_resolution_types_every_task_in_the_design_chain
origin: config/chains/default.yaml -- The V1 library had no task producing `mr_meta` (the legacy `on.mr.describe` hook went with the old registry), so every draft opened with the work item's title and no labels, and a repo whose CI requires a label failed its first pipeline. `describe_merge_request` is its own node because a node wholly produces one kind or declares none, and `open` produces nothing.

## REQ default-chain-rebases-before-opening-the-draft

The default chain's `draft_merge_request` node SHALL rebase the worktree onto
the item's base branch, as its first step, before opening the draft merge
request, and SHALL persist the moved base as the item's own `base_ref`. A
re-entry into this node after any gate rejection recorded since the node last
completed, whichever node the rejection re-entered at, SHALL rebase the root
branch even when it is already pushed. A re-entry without one (a crashed `open`
retried, or a node that never completed) SHALL NOT force-rewrite a pushed
branch. A workspace item's changed members SHALL be forced exactly when the root
is (Kraft-qn9lh).
enforced-by: tests/executor/test_mr_rebase_dispatch.py::test_a_builtin_mr_rebase_task_dispatches_to_the_rebase_builtin[undeclared], tests/executor/test_mr_rebase_dispatch.py::test_a_builtin_mr_rebase_task_dispatches_to_the_rebase_builtin[declared], tests/executor/test_mr_rebase_dispatch.py::test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection[crashed-retry], tests/executor/test_mr_rebase_dispatch.py::test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection[after-a-gate-rejection], tests/executor/test_mr_rebase_dispatch.py::test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection[rejection-already-run], tests/executor/test_mr_rebase_dispatch.py::test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection[never-completed-after-an-earlier-rejection], tests/executor/test_mr_rebase_dispatch.py::test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection[another-node-completed-since], tests/executor/test_mr_rebase_dispatch.py::test_a_pushed_branch_is_rebased_on_re_entry_only_after_a_gate_rejection[in-place-after-a-gate-rejection], tests/test_builtins_rebase_members.py::test_a_pushed_member_is_rebased_only_after_a_gate_rejection[crashed-retry], tests/test_builtins_rebase_members.py::test_a_pushed_member_is_rebased_only_after_a_gate_rejection[after-a-gate-rejection], tests/executor/test_default_chain.py::test_a_rebase_in_draft_merge_request_does_not_restart_merge_request_feedback
origin: config/chains/default.yaml §draft_merge_request -- Kraft-3llig. `draft_merge_request` opened against whatever `base` was when the worktree was cut, since nothing rebased it first; `builtins.mr_rebase` already existed for exactly this (`refresh_worktree_base` right before `open_mr`) but `BuiltinAction` had no member naming it, so no chain could reach it. Bound as `kraft.mr_rebase`, not a `ForgeAction`, because the rebase itself is pure local git -- the node's other task is the one that talks to the forge. The node moved from the `tasks` shorthand to `steps` so the rebase finishes before `open` runs rather than racing it (`exec-node-orders-concurrent-task-groups`). The pushed-branch guard (`refresh_worktree_base`'s own) covers a re-entry nobody asked for: a reviewer already reading the branch is not silently rewritten. A gate rejection is somebody asking (Kraft-79qf5): a final_review reject to this node printed "nothing to rebase" against a main that had moved, and CI passed on the old head. `store.rejected_since_completed` is the signal, read from the event log because entering the node already spends `last_rejection`; `_push`'s lease still refuses to overwrite a person's commits. A workspace member's pushed branch kept its stale base until Kraft-qn9lh: `_rebase_members` never passed `force`, so the member's merge request's green CI never saw its new base.

## REQ mr-rebase-is-bounded-by-its-task-time-cap

`kraft.mr_rebase`'s `git rebase` subprocess SHALL be bounded by the task's own
time cap, the same one every other task launch is killed at. Past it, the
rebase SHALL be aborted and the stop recorded the way any other time-capped
task's is -- `capped_out`, `time_cap_reached`, `time_capped` -- not a distinct
stop kind. A caller that passes no time cap (`/retry`, `/resume`, gate
self-retry, `mr_rebase_forced`'s conflict rebase) SHALL keep running
unbounded, as before this requirement.
enforced-by: tests/test_builtins_rebase.py::test_mr_rebase_aborts_and_reports_capped_out_when_the_rebase_hangs, tests/executor/test_mr_rebase_dispatch.py::test_a_builtin_mr_rebase_task_dispatches_to_the_rebase_builtin[undeclared], tests/executor/test_mr_rebase_dispatch.py::test_a_builtin_mr_rebase_task_dispatches_to_the_rebase_builtin[declared]
origin: src/kraft/builtins.py §refresh_worktree_base, §mr_rebase -- Kraft-3llig. `mr_rebase` had no `time_cap` parameter and `refresh_worktree_base`'s `git rebase` `subprocess.run` had no `timeout=` (only `upstream_head`'s fetch has one, a fixed 60s): a hanging pre-rebase hook or a smudge/LFS filter held the worker slot forever. Reuses `caps.TIME_CAPPED`/`LimitEvent.TIME_CAP_REACHED`, the existing stop `adapters.subprocess.run_task` and `dispatch.time_capped_session` already record a time cap with, rather than inventing a new one.

## REQ workspace-members-are-rebased-before-the-draft

WHEN `kraft.mr_rebase` runs for a workspace item, the system SHALL first rebase
each changed member (one `open_mr` would publish) onto that member's own base
branch, under the same time cap, and SHALL leave an unchanged member alone.
WHEN the root had committed a head of a changed member's branch other than its
current one (one the member's base does not contain), whether the member moved
in this call or a person rebased it by hand, the system SHALL commit the root's
pointer to the member's current head before rebasing the root, so the root is
left clean, and SHALL stop for a person instead when that member is off the
item's branch. A pointer the root never took SHALL be left alone, as SHALL one
git cannot judge (the member has no `origin/<base>` ref, or lacks the commit).
A member's move SHALL NOT be written to the item's `base_ref`, SHALL be
reported as a base change to a node that declares `on_base_changed`, and SHALL
be held for that node until it next completes, even when a later member or the
root then stops it. A member's
conflict SHALL end the task as the root's would, naming the member and its
own base branch for the walk to hand on
(`a-workspace-members-conflict-goes-to-the-nodes-handler`), without losing the root pointer commit for a member that had
already moved.
enforced-by: tests/test_builtins_rebase_members.py::test_a_changed_member_is_rebased_and_the_root_repointed_at_it[False-done], tests/test_builtins_rebase_members.py::test_a_changed_member_is_rebased_and_the_root_repointed_at_it[True-base_moved], tests/test_builtins_rebase_members.py::test_an_unchanged_member_is_not_touched, tests/test_builtins_rebase_members.py::test_a_member_conflict_stops_the_item_naming_the_member, tests/test_builtins_rebase_members.py::test_the_root_commits_no_pointer_it_had_not_committed[member-origin], tests/test_builtins_rebase_members.py::test_the_root_commits_no_pointer_it_had_not_committed[no-member-origin], tests/test_builtins_rebase_members.py::test_a_later_members_conflict_keeps_the_earlier_members_repoint[person-commits-pointer], tests/test_builtins_rebase_members.py::test_a_later_members_conflict_keeps_the_earlier_members_repoint[retry-repoints], tests/test_builtins_rebase_members.py::test_a_later_members_conflict_keeps_the_earlier_members_repoint[member-left-off-its-branch], tests/test_builtins_rebase_members.py::test_a_member_that_runs_past_the_time_cap_stops_before_the_root, tests/test_builtins_rebase_members.py::test_a_root_file_conflict_gets_no_gitlink_sentence
origin: src/kraft/builtins.py §_rebase_members -- Kraft-ei38e. A member's branch is cut from the root's pinned gitlink, and nothing rebased it before its draft opened; only a conflict at `ci_poll`/`merge` ever did (`_rebase_conflict_away`). The root's pointer commit keeps `assert_clean` from refusing the root's own draft over a gitlink left at the member's pre-rebase head. `scope: once` is kept: the builtin walks the members itself, so the library, templates and seeded homes need no change. Kraft-uf9ul: after a member's conflict stop, the person rebases the member by hand; the retry then saw no move and never repointed the root, whose gitlink still sat at the member's old head. The repoint now follows the root's recorded pointer, not this call's move.

## REQ a-root-gitlink-conflict-is-explained

WHEN the root's pre-MR rebase conflicts only on member pointers that
`kraft.mr_rebase` just moved (the root's base branch moved the same pointer),
the system SHALL stop the item with git's own conflict text followed by a
sentence per pointer naming the member, saying the base branch also moved it,
and how to resolve it. A root conflict on any other path SHALL carry git's text
alone.
enforced-by: tests/test_builtins_rebase_members.py::test_a_root_gitlink_conflict_says_how_to_resolve_it, tests/test_builtins_rebase_members.py::test_a_root_file_conflict_gets_no_gitlink_sentence
origin: src/kraft/builtins.py §_explain_gitlink_conflict -- Kraft-xvwye. After the member repoint commit (Kraft-ei38e), a root whose base also moved that pointer stopped with git's raw submodule-conflict hint, which never says the member had just been rebased. The unmerged paths are read with `git diff --diff-filter=U` before the abort and ride on `RebaseConflict.paths`.

## REQ a-rebase-abort-is-bounded

`git rebase --abort`, run after a rebase conflict or a timed-out rebase, SHALL
be bounded by a short fixed timeout of its own, whatever time cap the caller
had. Past it, the system SHALL raise the same error the caller would have seen
(a conflict or a timed-out rebase), saying that the abort also timed out and the
worktree was left mid-rebase for a human.
enforced-by: tests/test_builtins_rebase.py::test_a_hanging_rebase_abort_is_bounded_and_says_so[conflict], tests/test_builtins_rebase.py::test_a_hanging_rebase_abort_is_bounded_and_says_so[timed_out]
origin: src/kraft/builtins.py §_abort_rebase -- Kraft-ujep9. Both aborts in `refresh_worktree_base` ran with no `timeout=`, so a hook that also fires on the abort (`reference-transaction` does; `post-checkout` does not, on current git) held the worker slot forever after the time cap had already fired. A fixed 30s (`REBASE_ABORT_TIMEOUT_S`), not the remaining cap: the cap may already be spent.

## REQ a-draft-with-no-metadata-opens-with-the-default-body

IF a work item reaches its draft merge request with no merge-request metadata
written, THEN the system SHALL still open the draft, titled after the work
item, unlabelled, with Kraft's default description.
enforced-by: tests/api/test_default_chain_walk.py::test_with_no_merge_request_metadata_the_draft_opens_with_the_default_body, tests/adapters/forge/test_run.py::test_open_mr_without_the_artifact_opens_the_default_body
origin: src/kraft/adapters/forge/mr.py §read_mr_meta -- an MR must still open when the metadata is gone; this is kept for an item that skips the describe node.

## REQ default-chain-retests-a-rebased-head

When the default chain's post-draft feedback moves the worktree base, the
system SHALL restart at the verification node, so the rebased head is tested
and reviewed again before the chain goes on. It SHALL do so as well when that
node parks after the move, before it completes, even when the park's poller
re-enters it first, and when the move is a workspace member's over a root that
is done or still waiting. Over a root that parked, stopped or failed, the
root's own outcome SHALL stand, and the member's move SHALL be held until the
node next completes, unless that outcome is a merge-queue drop, which has its
own restart. The move SHALL be held as well when the member's push fails or a
server stop cuts the task short after it. When the node stops for a person
after the move, the item SHALL stay on that node, and the restart SHALL run
the next time the node is walked, unless the node was skipped or a retry
re-verified it. A restart SHALL be written whole or not at all.
enforced-by: tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[completes], tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[parks-on-the-review-wait], tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[rate-limited], tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[parks-and-its-poller-re-enters-first], tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[rate-limited-and-its-poller-re-enters-first], tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[a-member-moved-under-a-repaired-root], tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[a-member-moved-under-a-rate-limited-root], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-rate-limit-on-the-root-parks-it-ci_poll], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-failure-on-the-root-is-its-own-ci_poll], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-stop-for-a-person-on-the-root-is-not-hidden-ci_poll], tests/executor/test_base_change.py::test_a_restart_cut_short_writes_none_of_itself, tests/executor/test_default_chain.py::test_a_stop_after_a_rebase_keeps_what_a_restart_must_not_overwrite[pause], tests/executor/test_default_chain.py::test_a_stop_after_a_rebase_keeps_what_a_restart_must_not_overwrite[question], tests/executor/test_default_chain.py::test_a_stop_after_a_rebase_keeps_what_a_restart_must_not_overwrite[server-restart], tests/executor/test_default_chain.py::test_a_stop_after_a_rebase_keeps_what_a_restart_must_not_overwrite[skip], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-declared-restart-re-verifies-it-past-a-root-still-waiting-ci_poll], tests/templates/test_library.py::test_the_design_chain_implements_then_verifies_then_briefs_before_the_draft, tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-server-stop-on-the-root-keeps-the-members-move-ci_poll], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-failed-push-of-the-rebased-member-keeps-its-move-ci_poll], tests/templates/test_workspace_publication.py::test_a_member_dropped_from_its_merge_train_stays_open[declares-a-base-restart]
origin: config/chains/default.yaml -- Kraft-bjw6a. `merge_request_feedback` declares `on_base_changed: {restart_from: verification}`, since its CI-conflict path force-rebases. `merge`'s own conflict rebase is not declared: without a declaration it re-checks CI on the rebased head itself, and a restart from there would cross `final_review`.

## REQ a-members-move-outlasts-a-step-mates-park

WHEN a workspace member's base moves in a node that declares
`on_base_changed`, the system SHALL restart the node's declared span exactly
once for that move: at once when the move's own task reports it, or, if
another task in the same step parks the step, when the node next completes.
enforced-by: tests/executor/test_base_change.py::test_a_members_move_restarts_the_span_once[step-mate-parks], tests/executor/test_base_change.py::test_a_members_move_restarts_the_span_once[alone], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-declared-restart-re-verifies-it-ci_poll], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[a-declared-restart-re-verifies-it-merge]
origin: src/kraft/adapters/forge/run.py §run_task -- a member's move never reaches `base_ref`, which is the root's, so its task's `base_moved` was its only record, and a step-mate's park outranks `base_moved` in the step's verdict. The move is held at its push (`_rebase_conflict_away`), and the restart ends the hold.

## REQ a-refused-member-rebase-holds-no-restart

IF the forge refuses a workspace member's conflict rebase at the merge because
the final review pinned the heads and the forge holds a commit Kraft didn't
push, THEN the system SHALL hold no base-change restart for that move, and
SHALL send the item back to that review instead.
enforced-by: tests/adapters/forge/test_run_reviewed_head.py::test_a_members_rebase_the_forge_refuses_goes_back_for_review_holding_no_restart
origin: src/kraft/adapters/forge/run.py §_rebase_conflict_away -- a member's move is held at its push, pushed or not, except a push the forge refuses after the final review: a hold left by it would outlast the review the item goes back to and restart the span again after the merge lands.

## REQ an-undeclared-conflict-rebase-waits-for-the-rebased-heads-ci

When a forge node rebases a merge request's conflict away and declares no
`on_base_changed` restart to verify the rebased head again, the system SHALL
neither report that node's check passed nor merge until it has read a settled
green pipeline for the rebased head itself.
enforced-by: tests/adapters/forge/test_run_chain.py::test_a_ci_poll_conflict_rebase_is_never_a_green_check[undeclared-it-waits-for-the-rebased-heads-ci], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[undeclared-it-waits-for-the-rebased-heads-ci-ci_poll], tests/templates/test_workspace_publication.py::test_a_members_conflict_is_rebased_onto_its_own_origin[undeclared-it-waits-for-the-rebased-heads-ci-merge]
origin: src/kraft/adapters/forge/run.py §_run_one -- Kraft-tx0dz. A member's rebase reports its move only to a declared restart (Kraft-puqxq), and `ci_poll` reported a rebased head green on the pipeline of the head before it. The forge's pipeline for the pushed head is the verification: `render_ci` reads a pipeline for another head as pending, and `merge` reads it again before `forge.merge`.

## REQ base-change-restart-passes-an-approved-gate

A base-change restart after a clean rebase SHALL NOT reopen any gate in its
span that was already approved but a `chain_finalized` one, which SHALL reopen
with the reason `base_changed`; the restarted walk SHALL pass over each other one. A restart
after an explicit conflict handler resolved a rebase conflict SHALL reopen every
approved gate in its span, whether the conflict arose inside the walk or when
`/retry` or `/resume` refreshed the worktree.
enforced-by: tests/executor/test_default_chain.py::test_a_rebase_in_post_draft_feedback_retests_and_rereviews_the_rebased_head[completes], tests/executor/test_base_change.py::test_a_clean_restart_passes_every_approved_gate_in_its_span[approved], tests/executor/test_base_change.py::test_a_clean_restart_passes_every_approved_gate_in_its_span[a-refused-rewind], tests/executor/test_base_change.py::test_a_clean_restart_passes_every_approved_gate_in_its_span[but-the-final-gate], tests/executor/test_base_change.py::test_a_resolved_conflict_reopens_the_approved_gates_in_its_span, tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_goes_to_the_nodes_handler[retry], tests/executor/test_door_conflict.py::test_a_conflict_at_the_door_goes_to_the_nodes_handler[resume]
origin: src/kraft/executor/walk.py §_restart_for_base_change -- Omid's decision: a clean rebase, the forge's forced rebase included, changes nothing a gate saw; a resolved conflict changed code no gate saw, so a human approves again. Distinct from `retry-reopens-invalidated-gates`: a restart is the walk's answer to a moved base, not an operator's retry.

## REQ optional-pre-draft-gate-keeps-work-local

A chain MAY declare a gate before draft merge-request creation. Until that gate
is approved, the work item SHALL remain local and SHALL NOT create a merge
request.
enforced-by: tests/templates/test_publication_chain_order.py::test_a_pre_draft_gate_keeps_the_work_local

## REQ final-gate-governs-merge-request-readiness

After final-gate approval, the system SHALL mark the draft merge request ready
for external approval and merge.
enforced-by: tests/templates/test_publication_chain_order.py::test_the_seeded_default_chain_publishes_in_the_required_order, tests/templates/test_publication_chain_order.py::test_nothing_readies_or_merges_before_the_final_gate[node-task-mr.mark_ready]

## REQ external-wait-has-configurable-timeout-and-polling

An external-wait task SHALL allow configuration of its timeout and polling
intervals, subject to applicable policy limits. Its timeout is its task's own
`total_time_cap_minutes`.
enforced-by: tests/test_waits.py::test_a_wait_resolves_its_bounds_through_the_task_policy[authored], tests/test_waits.py::test_a_wait_resolves_its_bounds_through_the_task_policy[seed-default], tests/test_waits.py::test_a_wait_resolves_its_bounds_through_the_task_policy[default-clamped-to-maximum], tests/test_waits.py::test_a_wait_over_the_administrator_maximum_is_refused_when_the_item_is_filed, tests/adapters/forge/test_run_chain.py::test_the_executor_hands_the_task_s_resolved_wait_to_the_forge, tests/test_waits.py::test_an_items_policy_override_shortens_its_own_wait_and_no_other_items, tests/test_waits.py::test_a_policy_change_rebounds_an_open_wait_from_its_next_observation, tests/templates/test_time_caps.py::test_a_wait_timeout_written_before_ruling_196_reads_as_the_tasks_total_cap

## REQ external-wait-does-not-hold-an-active-worker

When an external condition is pending, the task SHALL persist its wait state
and next observation time, then release its worker resources.
enforced-by: tests/test_waits.py::test_pending_wait_releases_worker_and_reschedules_with_backoff, tests/adapters/forge/test_waits.py::test_merge_hands_a_pending_pipeline_back_to_the_scheduler

## REQ external-waits-use-a-shared-due-scheduler

The system SHALL use one scheduler to observe due external waits. It SHALL
increase a wait's observation interval from its configured initial interval up
to its configured maximum interval while the condition remains pending.
enforced-by: tests/test_waits.py::test_interval_grows_from_initial_to_max_while_pending, tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[ci], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[automated-review], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[external-approval], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[merge-completion], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[post-merge-ci], tests/test_waits.py::test_a_node_waiting_on_two_conditions_is_due_at_the_earlier_one, tests/api/test_wait_scheduler_startup.py::test_the_server_s_scheduler_observes_a_wait_parked_before_it_started, tests/test_waits.py::test_a_retry_on_a_run_fork_starts_a_fresh_wait

## REQ external-wait-timeout-needs-human

When an external-wait task reaches its configured timeout, the system SHALL
stop for human action and SHALL NOT classify the timeout as a code failure,
except an `mr.automated_review` wait on its collect path, or one waiting for a
bot, which settles.
enforced-by: tests/adapters/forge/test_run_review.py::test_a_check_with_nothing_reading_it_takes_the_direct_path_and_its_timeout_stops, tests/test_waits.py::test_wait_timeout_stops_for_human_and_is_not_a_code_failure, tests/adapters/forge/test_merge_watch.py::test_a_post_merge_pipeline_that_never_settles_times_out_for_a_human[a-pending-run-times-out], tests/test_waits.py::test_a_wait_timeout_and_a_loop_cap_are_reported_apart, tests/executor/test_stuck_escalation.py::test_a_stop_outside_the_stuck_set_goes_straight_to_a_human[wait timeout-declared], tests/executor/test_stuck_escalation.py::test_a_stop_outside_the_stuck_set_goes_straight_to_a_human[wait timeout-undeclared], tests/templates/test_workspace_publication.py::test_a_root_approval_that_never_comes_times_out_for_a_human

## REQ post-merge-wait-ends-when-no-ci-runs

When the merge commit has no CI run at all once a short grace is up, the
post-merge CI wait SHALL end, recording that nothing was checked, and SHALL NOT
wait out its timeout; a commit with any run, pending included, SHALL keep
waiting.
enforced-by: tests/adapters/forge/test_merge_watch.py::test_a_post_merge_pipeline_that_never_settles_times_out_for_a_human[no-run-past-the-grace], tests/adapters/forge/test_merge_watch.py::test_a_post_merge_pipeline_that_never_settles_times_out_for_a_human[no-run-within-the-grace], tests/adapters/forge/test_merge_watch.py::test_a_post_merge_pipeline_that_never_settles_times_out_for_a_human[a-pending-run-times-out]

## REQ post-merge-wait-watches-the-merge-commit

The post-merge CI wait SHALL read the CI of the commit the item merged, kept
from its first observation, and SHALL NOT move to a newer commit on the base
branch because one has merged since.
enforced-by: tests/adapters/forge/test_merge_watch.py::test_merge_watch_stays_on_the_merge_commit_when_the_base_moves, tests/adapters/forge/test_merge_watch.py::test_a_later_red_commit_is_not_this_items_break, tests/adapters/forge/test_merge_watch.py::test_with_no_merge_commit_the_first_tip_is_kept[no-merge-request], tests/adapters/forge/test_merge_watch.py::test_with_no_merge_commit_the_first_tip_is_kept[merged-without-a-commit]
origin: src/kraft/adapters/forge/run.py

## REQ post-merge-wait-follows-a-superseded-run

WHEN the watched commit's run was cancelled and the base branch has moved past
that commit, the post-merge CI wait SHALL move to the base's tip, record the
move as an event and restart its no-CI grace, and a cancel while the watched
commit is the tip SHALL stop for a person.
enforced-by: tests/adapters/forge/test_merge_watch.py::test_a_superseded_run_moves_the_watch_to_the_new_tip, tests/adapters/forge/test_merge_watch.py::test_a_cancel_on_the_tip_still_stops_for_a_person, tests/adapters/forge/test_merge_watch.py::test_a_move_restarts_the_no_ci_grace
origin: src/kraft/adapters/forge/run.py

## REQ scope-time-caps-bound-their-own-scope

A time cap MAY be configured on the work item (its instance, repository, chain
or its own override), a node, a step or a task, and each configured cap SHALL
bound that scope's own elapsed time: `time_cap_minutes` its running time,
leaving out paused, external-wait, gate and rate-limited time, and
`total_time_cap_minutes` its wall clock, leaving out only a manual pause. A
child scope's cap SHALL NOT exceed its parent's among the chain, node, step and
task: one that does SHALL be refused when the chain loads and when a work item
is filed, retried or its override set, naming both scopes. A default SHALL be
a default, not a ceiling: any scope MAY set more, up to its level's
administrator maximum (`cap-defaults-and-maxima-are-set-per-
level`). A work item's item-wide cap SHALL be its own, which MAY exceed the
chain's up to the `work_item` maximum and SHALL meet any scope's own cap; its
cap on a path SHALL only tighten what the chain or the item already set. A gate's timeout
SHALL bound the gate's wait, under the total caps around it. Reaching a cap
SHALL stop the running process and stop the work item for human action, naming
the scope, and SHALL NOT be treated as a code failure: it SHALL spend no
recovery or fix-loop attempt and SHALL NOT trigger stuck escalation.
enforced-by: tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[task-time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[step-time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[node-time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[chain-time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[item-time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[task-total_time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[node-total_time_cap_minutes], tests/executor/test_time_caps.py::test_each_levels_cap_stops_its_own_scope_and_names_it[item-total_time_cap_minutes], tests/executor/test_time_caps.py::test_a_task_cap_under_a_larger_step_cap_stops_the_task_at_its_own_value, tests/executor/test_time_caps.py::test_a_launch_under_a_spent_cap_is_refused_and_nothing_runs, tests/executor/test_time_caps.py::test_the_kill_reaches_a_sandboxs_container, tests/executor/test_time_caps.py::test_running_time_leaves_out_paused_wait_gate_and_rate_limited_time[pause], tests/executor/test_time_caps.py::test_running_time_leaves_out_paused_wait_gate_and_rate_limited_time[gate], tests/executor/test_time_caps.py::test_running_time_leaves_out_paused_wait_gate_and_rate_limited_time[wait], tests/executor/test_time_caps.py::test_running_time_leaves_out_paused_wait_gate_and_rate_limited_time[rate_limited], tests/executor/test_time_caps.py::test_the_wall_clock_leaves_out_only_a_manual_pause[pause-95], tests/executor/test_time_caps.py::test_the_wall_clock_leaves_out_only_a_manual_pause[gate-35], tests/executor/test_time_caps.py::test_a_cap_stop_spends_no_attempt_and_is_not_escalated, tests/executor/test_time_caps.py::test_a_parked_item_past_its_total_cap_is_stopped_for_a_human[waiting], tests/executor/test_time_caps.py::test_a_gate_past_its_timeout_stops_naming_the_gate_and_stays_answerable, tests/templates/test_time_caps.py::test_a_child_cap_above_its_parents_is_refused_when_the_item_is_filed[task-over-step-time_cap_minutes], tests/templates/test_time_caps.py::test_a_child_cap_above_its_parents_is_refused_when_the_item_is_filed[step-over-node-total_time_cap_minutes], tests/templates/test_time_caps.py::test_a_child_cap_above_its_parents_is_refused_when_the_item_is_filed[node-over-chain-time_cap_minutes], tests/templates/test_time_caps.py::test_a_child_cap_above_its_parents_is_refused_at_load[time_cap_minutes], tests/templates/test_time_caps.py::test_an_items_path_cap_above_the_one_it_lands_on_is_refused[path-over-its-own-total_time_cap_minutes], tests/templates/test_time_caps.py::test_a_scope_may_raise_a_cap_above_the_default_up_to_the_maximum[node-time_cap_minutes], tests/templates/test_time_caps.py::test_a_scope_past_the_maximum_is_refused_even_with_no_parent_cap[total_time_cap_minutes], tests/templates/test_time_caps.py::test_an_item_may_raise_its_own_cap_above_the_chains_up_to_the_maximum[time_cap_minutes], tests/templates/test_time_caps.py::test_a_retry_raising_a_cap_above_its_parents_is_refused_naming_both[time_cap_minutes], tests/templates/test_time_caps.py::test_a_retry_raising_a_cap_above_its_parents_is_refused_naming_both[total_time_cap_minutes], tests/executor/test_time_cap_launches.py::test_each_levels_default_binds_every_scope_of_its_kind_that_set_none, tests/executor/test_time_cap_launches.py::test_raising_the_items_own_cap_unsticks_a_capped_item, tests/executor/test_time_cap_launches.py::test_a_gate_review_launches_under_its_gates_time_cap, tests/executor/test_time_cap_launches.py::test_only_an_automatic_escalation_turn_runs_under_its_nodes_time_cap[auto], tests/executor/test_time_cap_launches.py::test_a_session_adopted_after_a_restart_is_killed_at_its_caps_deadline[a-chain-task], tests/executor/test_time_cap_launches.py::test_the_poller_does_not_stop_an_item_that_moved_since_it_measured[status], tests/templates/test_time_caps.py::test_a_gate_timeout_past_its_total_cap_is_refused, tests/api/test_item_policy.py::test_intake_refuses_an_override_naming_the_field[wait-cap-raised], tests/api/test_item_policy.py::test_a_patch_refuses_an_override_naming_the_field_and_keeps_the_old_one[wait-cap-raised]
origin: src/kraft/caps.py §at_launch -- (a default is not a ceiling; an item may raise its own cap). Omid, 2026-09-22: "at any level that it's configured, it applies ... caps can[not] be configured to be more than a parent cap. So if a step has 10 mins, the task inside that step can't set it to 20 mins." The refusal is `ResolvedChain._check_caps` (src/kraft/templates/models.py), run by `check_scopes` at load, intake and PATCH; the ratchet is `InstancePolicy.apply_template_override`, and an item layer meets (`WorkItemPolicy.apply_to`). A wait's timeout became its task's total cap, so `wait_timeout_minutes` is retired and still read.

## REQ a-resumed-cli-session-is-counted-once

WHEN a session resumes an earlier session's agent CLI session (a paused task
resumed, or a later turn of an escalation thread), the system SHALL record for
it only the tokens and cost it added to that CLI session's running totals,
and SHALL record its cost as unknown when the earlier session's is unknown.
enforced-by: tests/store/test_resumed_usage.py::test_a_resumed_session_records_only_what_it_spent_itself, tests/store/test_resumed_usage.py::test_a_resumed_escalation_turn_skips_a_refused_turn_between, tests/store/test_resumed_usage.py::test_an_unknown_earlier_cost_leaves_the_resumed_cost_unknown, tests/store/test_resumed_usage.py::test_a_new_cli_session_is_not_netted_against_an_earlier_one, tests/store/test_resumed_usage.py::test_a_resumed_session_nets_each_kind_of_token, tests/store/test_resumed_usage.py::test_a_paused_estimate_is_not_doubled_by_a_resumed_reset, tests/test_usage_amp.py::test_a_resumed_thread_keeps_its_own_requests, tests/test_usage_cursor.py::test_a_resumed_chat_is_not_netted_against_the_earlier_log, tests/test_usage_antigravity.py::test_a_resumed_conversation_is_not_netted_against_the_earlier_log
origin: src/kraft/store/sessions.py §_own_share -- Kraft-s7c04.62: the CLI's cost and modelUsage are cumulative per session id, so a resumed row repeated what the paused row already recorded and usage_rollup counted it twice. Kraft-wz83s review round 2: `_settle_cost`'s costless-exit estimate (round 1) must not price this same cumulative-tokens case either, or a paused turn's own estimate is doubled by the resumed turn's. Kraft-tugdf.23: cursor, amp and antigravity logs count only their own requests, so `Reader.running_totals` is False for them and nothing is netted.

## REQ cap-defaults-and-maxima-are-set-per-level

The instance policy's cap defaults and maxima -- `time_cap_minutes`,
`total_time_cap_minutes`, `token_budget` and `budget_usd` -- SHALL be set per
level of scope: `work_item`, `nodes`, `steps` and `tasks`. A level's default
SHALL apply to every scope of that kind unless the chain, a node, step or task,
or the work item's own override sets a value, which then SHALL hold for every
scope under it that sets none. An explicit value MAY exceed its level's default
but SHALL NOT exceed that level's maximum; a level's maximum SHALL bound every
narrower level too. A narrower level's default or maximum SHALL NOT exceed a
broader one's, and a default SHALL NOT exceed its level's maximum: either is
refused when the policy loads, naming both. The work item's own override SHALL
set its `work_item`-level value, bounded by the `work_item` maximum. A flat cap
in `defaults:` or `maxima:` SHALL be refused at load, naming the level form; a
snapshot frozen with one SHALL still read, as the work item's. Every other
default and maximum stays flat.
enforced-by: tests/templates/test_time_caps.py::test_a_flat_cap_is_refused_at_load_naming_its_level[defaults-time_cap_minutes], tests/templates/test_time_caps.py::test_a_flat_cap_is_refused_at_load_naming_its_level[defaults-token_budget], tests/templates/test_time_caps.py::test_a_flat_cap_is_refused_at_load_naming_its_level[maxima-time_cap_minutes], tests/templates/test_time_caps.py::test_a_flat_cap_is_refused_at_load_naming_its_level[maxima-token_budget], tests/templates/test_time_caps.py::test_a_narrower_levels_cap_above_a_broader_ones_is_refused_naming_both[task-over-step-defaults], tests/templates/test_time_caps.py::test_a_narrower_levels_cap_above_a_broader_ones_is_refused_naming_both[task-over-work-item-past-unset-levels-maxima], tests/templates/test_time_caps.py::test_a_levels_default_above_its_maximum_is_refused_naming_both, tests/templates/test_time_caps.py::test_each_scope_runs_under_its_levels_default_where_nothing_set_one[time_cap_minutes], tests/templates/test_time_caps.py::test_each_scope_runs_under_its_levels_default_where_nothing_set_one[budget_usd], tests/templates/test_time_caps.py::test_a_value_the_chain_or_the_item_sets_replaces_every_levels_default_under_it[time_cap_minutes], tests/templates/test_time_caps.py::test_a_value_the_chain_or_the_item_sets_replaces_every_levels_default_under_it[token_budget], tests/templates/test_time_caps.py::test_a_scope_may_exceed_its_levels_default_but_not_its_levels_maximum[total_time_cap_minutes], tests/templates/test_time_caps.py::test_a_scope_may_exceed_its_levels_default_but_not_its_levels_maximum[budget_usd], tests/templates/test_time_caps.py::test_an_items_own_cap_is_bounded_by_the_work_item_maximum_its_paths_by_their_levels[time_cap_minutes], tests/templates/test_time_caps.py::test_a_snapshot_frozen_before_ruling_211_reads_its_flat_maxima_as_the_work_items, tests/executor/test_time_cap_launches.py::test_each_levels_default_binds_every_scope_of_its_kind_that_set_none, tests/executor/test_budget_caps.py::test_each_levels_default_budget_caps_every_scope_of_its_kind, tests/api/test_settings.py::test_a_get_then_put_round_trip_keeps_every_key_and_refreshes_the_ceiling, tests/api/test_settings.py::test_a_save_with_a_flat_cap_is_refused_naming_its_level_and_writes_nothing
origin: src/kraft/policy.py §InstancePolicy.at_level -- the levels are `CapLevels` (src/kraft/cap_levels.py). Omid, 2026-09-22: a default no longer binds each task's own run. Each scope reads its caps at its level through `MaterializedChain.policy_for` and `work_item_policy`, so `kraft.caps` holds no default rule of its own (it had `_explicit`); the refusals are `ResolvedChain._check_caps`, the check every door runs.

## REQ scope-budgets-cap-their-own-spend

A `token_budget` or `budget_usd` MAY be configured on the work item, a node, a
step or a task, and each SHALL cap the spend of the launches inside that scope
not the whole work item's. A launch SHALL be refused, and the
work item stopped for human action naming the scope, when its own scope or any
enclosing scope has reached its cap. A child scope's budget SHALL NOT exceed
its parent's, refused as a time cap is. A level's default budget SHALL cap
every scope of its kind that nothing set one for, and any scope MAY set more
up to its level's maximum; a work item's item-wide budget MAY exceed the
chain's up to the `work_item` maximum. An
escalation turn's spend SHALL count as its node's. A `token_budget` SHALL count
every token a launch spent: uncached input, cache writes, cache reads and
output, however they are stored (Decision 18). A launch whose cost was never reported
SHALL count as unknown spend, never as free, so a dollar cap over unknown
spend SHALL stop for human action. The instance `budget.work_item_usd` and
`budget.daily_usd` SHALL remain the outer ceilings.
enforced-by: tests/executor/test_budget_caps.py::test_a_token_budget_caps_its_own_scopes_spend[task], tests/executor/test_budget_caps.py::test_a_token_budget_caps_its_own_scopes_spend[step], tests/executor/test_budget_caps.py::test_a_token_budget_caps_its_own_scopes_spend[node], tests/executor/test_budget_caps.py::test_a_token_budget_caps_its_own_scopes_spend[chain], tests/executor/test_budget_caps.py::test_a_token_budget_caps_its_own_scopes_spend[item], tests/executor/test_budget_caps.py::test_a_budget_usd_caps_its_own_scopes_spend[task], tests/executor/test_budget_caps.py::test_a_budget_usd_caps_its_own_scopes_spend[node], tests/executor/test_budget_caps.py::test_a_budget_usd_caps_its_own_scopes_spend[item], tests/executor/test_budget_caps.py::test_an_enclosing_scopes_cap_refuses_a_launch_its_own_would_allow, tests/executor/test_budget_caps.py::test_unknown_spend_is_never_counted_as_free, tests/executor/test_budget_caps.py::test_the_instance_budget_stays_the_outer_ceiling, tests/executor/test_budget_caps.py::test_a_scope_budget_stop_names_its_scope, tests/executor/test_policy_enforcement.py::test_token_budget_refuses_the_next_agent_launch[at], tests/templates/test_time_caps.py::test_a_child_budget_above_its_parents_is_refused_naming_both[token_budget-20-10], tests/templates/test_time_caps.py::test_a_child_budget_above_its_parents_is_refused_naming_both[budget_usd-2.5-1], tests/templates/test_time_caps.py::test_an_item_may_raise_its_own_budget_above_the_chains_up_to_the_maximum[token_budget-20-10], tests/templates/test_time_caps.py::test_a_budget_may_be_raised_above_the_default_up_to_the_maximum[budget_usd-9], tests/executor/test_budget_caps.py::test_an_escalation_turns_spend_counts_toward_its_nodes_budget, tests/executor/test_budget_caps.py::test_each_levels_default_budget_caps_every_scope_of_its_kind, tests/executor/test_budget_caps.py::test_cache_tokens_still_count_against_a_budget[tokens], tests/executor/test_budget_caps.py::test_cache_tokens_still_count_against_a_budget[usd]
origin: src/kraft/caps.py §budget_breach -- Omid, 2026-09-22: `token_budget` compared the whole item's spend at every scope; it now caps the scope that sets it, and `budget_usd` joins it. Unknown cost is Omid's default: "it counts as unknown, never as free, so a USD cap with unknown spend stops for a human rather than silently passing."

## REQ external-wait-covers-merge-request-lifecycle

The shared external-wait mechanism SHALL support CI completion, automated
review settlement, external approval, merge completion, post-merge CI, and a
CI pipeline named by id.
enforced-by: tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[ci], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[automated-review], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[external-approval], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[merge-completion], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[post-merge-ci], tests/test_waits.py::test_every_wait_kind_parks_and_is_resumed_by_the_one_scheduler[pipeline], tests/api/test_default_chain_walk.py::test_approving_every_gate_through_the_api_walks_the_default_chain_to_post_merge_ci, tests/templates/test_workspace_publication.py::test_a_root_merge_request_awaits_its_own_approval_then_merges_then_the_item_completes, tests/templates/test_workspace_publication.py::test_a_fallback_pointer_merge_request_is_followed_to_its_merge, tests/templates/test_workspace_publication.py::test_a_root_merge_request_opened_for_source_since_reverted_is_still_merged, tests/adapters/forge/test_waits.py::test_a_restart_mid_merge_asks_the_forge_to_merge_only_once[work_item_retried], tests/adapters/forge/test_waits.py::test_a_restart_mid_merge_asks_the_forge_to_merge_only_once[run_forked], tests/adapters/forge/test_waits.py::test_a_restart_mid_merge_asks_the_forge_to_merge_only_once[base_change_restart], tests/adapters/forge/test_waits.py::test_a_new_head_after_a_base_change_asks_for_the_merge_again, tests/templates/test_workspace_publication.py::test_a_restart_mid_the_root_merge_asks_the_forge_to_merge_it_once[root], tests/templates/test_workspace_publication.py::test_a_restart_mid_the_root_merge_asks_the_forge_to_merge_it_once[fallback-pointer], tests/adapters/forge/test_forge_cli_contract.py::test_find_mr_reads_a_merge_the_forge_already_holds_queued[glab], tests/adapters/forge/test_forge_cli_contract.py::test_find_mr_reads_a_merge_the_forge_already_holds_queued[gh]

## REQ automated-review-is-an-explicit-optional-task

A chain MAY declare a task that waits for automated merge-request review. When
no such task is declared, the system SHALL NOT expect automated review for that
chain.
enforced-by: tests/test_waits.py::test_a_chain_without_an_automated_review_task_never_waits_for_one, tests/adapters/forge/test_automated_review.py::test_a_repository_naming_no_reviewer_settles_clean_and_says_why[gh], tests/adapters/forge/test_automated_review.py::test_a_repository_naming_no_reviewer_settles_clean_and_says_why[glab]

## REQ automated-review-task-uses-ordinary-task-results

An automated-review task SHALL report ordinary pending, clean, actionable, or
error results. Actionable feedback SHALL enter
the declaring execution node's recovery or fix-loop controls; on the collect
path the wait reports pending, settled, or error instead, and actionable
feedback comes from the reading task. A wait that sets `config.watch_ci` SHALL also end
failed on a settled red pipeline.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_a_red_pipeline_the_review_wait_reads_is_the_ci_wait_s_finding, tests/adapters/forge/test_run_watch_ci.py::test_a_red_pipeline_the_review_wait_reads_goes_to_on_failure_first, tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[thread-fails], tests/adapters/forge/test_run_review.py::test_a_multi_repo_item_settles_each_repository_s_bot_on_its_own_memory[each-settles], tests/adapters/forge/test_waits.py::test_automated_review_reports_ordinary_task_results[pending], tests/adapters/forge/test_waits.py::test_automated_review_reports_ordinary_task_results[clean], tests/adapters/forge/test_waits.py::test_automated_review_reports_ordinary_task_results[actionable], tests/adapters/forge/test_waits.py::test_automated_review_reports_ordinary_task_results[error], tests/test_waits.py::test_actionable_automated_review_is_repaired_resynced_and_remeasured[on_failure], tests/test_waits.py::test_actionable_automated_review_is_repaired_resynced_and_remeasured[fix_loop], tests/adapters/forge/test_automated_review.py::test_a_bot_s_unresolved_feedback_is_actionable[gh], tests/adapters/forge/test_automated_review.py::test_a_bot_s_unresolved_feedback_is_actionable[glab], tests/adapters/forge/test_automated_review.py::test_a_review_check_still_running_is_pending[gh], tests/adapters/forge/test_automated_review.py::test_a_review_check_still_running_is_pending[glab], tests/test_waits.py::test_a_reviewer_error_stops_for_a_human_and_spends_no_repair, tests/adapters/forge/test_automated_review.py::test_a_withdrawn_bot_review_does_not_count[gh-dismissed-only], tests/adapters/forge/test_automated_review.py::test_a_withdrawn_bot_review_does_not_count[gh-dismissed-over-an-earlier-review], tests/adapters/forge/test_automated_review.py::test_a_withdrawn_bot_review_does_not_count[glab-resolved-only]

## REQ automated-review-implementation-is-not-template-configuration

Templates MAY name, in an automated-review task's `config`: which reviewers it
waits for, a bot login or a check name, in `reviewers`, whether Kraft
replies to a bot, `replies`, whether it resolves a bot's fixed threads,
`resolve_fixed`, the wait's `grace_period`, and whether it also
watches the merge request's CI, `watch_ci`,
which names what it looks at, not how it is read.
Templates SHALL NOT expose how a review is read, such as webhook event names,
commands, comment authors, free check-name keys, or API and CLI mechanics. The
selected task implementation SHALL own those details.
enforced-by: tests/test_waits.py::test_a_template_cannot_configure_how_automated_review_is_read[webhook_event], tests/test_waits.py::test_a_template_cannot_configure_how_automated_review_is_read[check_name], tests/test_waits.py::test_a_template_cannot_configure_how_automated_review_is_read[comment_author], tests/test_waits.py::test_a_template_cannot_configure_how_automated_review_is_read[command], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[repo], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[repo-list], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[task], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[repo-over-task], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[repo-says-none], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[item-over-repo-and-task], tests/adapters/forge/test_run_review.py::test_the_nearest_layer_s_reviewers_reach_the_review_task[none-anywhere], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[the-review], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[another-wait], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[malformed-entry], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[grace-period-on-the-review], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[grace-period-on-another-wait], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[watch-ci-on-another-wait], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[watch-ci-with-no-ci-wait-after-it], tests/adapters/forge/test_automated_review.py::test_a_reviewer_is_named_exactly_one_way_or_refused_at_load[both], tests/adapters/forge/test_automated_review.py::test_a_reviewer_is_named_exactly_one_way_or_refused_at_load[neither], tests/adapters/forge/test_automated_review.py::test_a_bot_review_is_pending_until_the_bot_reviews_the_head_then_clean[gh], tests/adapters/forge/test_automated_review.py::test_a_bot_review_is_pending_until_the_bot_reviews_the_head_then_clean[glab], tests/adapters/forge/test_automated_review.py::test_a_failed_review_check_is_actionable_with_its_output[gh], tests/adapters/forge/test_automated_review.py::test_a_failed_review_check_is_actionable_with_its_output[glab]

## REQ reviewer-entry-is-a-bot-or-a-check

A reviewer entry, on a task's `config`, in `repos.yaml`'s `automated_review`
or in an item's node override, SHALL be either a bot entry or a check entry by
its shape, and a key SHALL be checked against that kind alone. A stored entry
that names the other kind as null SHALL load as the kind it names. A bot entry
MAY say whether Kraft replies to the bot (`replies`) and whether it resolves the
threads whose fix it confirmed (`resolve_fixed`).
enforced-by: tests/adapters/forge/test_automated_review.py::test_a_reviewer_entry_is_a_bot_or_a_check[a-bot-with-replies], tests/adapters/forge/test_automated_review.py::test_a_reviewer_entry_is_a_bot_or_a_check[a-bot-with-resolve-fixed], tests/cli/test_item_reviewers.py::test_a_node_gets_its_reviewers_from_the_terminal[a-bot-with-replies], tests/cli/test_item_reviewers.py::test_a_node_gets_its_reviewers_from_the_terminal[a-bot-with-replies-and-resolve-fixed], tests/drafts/test_repos.py::test_a_save_keeps_the_yaml_only_automated_review_as_written, tests/adapters/forge/test_automated_review.py::test_a_reviewer_entry_is_a_bot_or_a_check[stored-bot-with-a-null-check], tests/adapters/forge/test_automated_review.py::test_a_reviewer_entry_is_a_bot_or_a_check[stored-check-with-a-null-bot], tests/adapters/forge/test_automated_review.py::test_a_reviewer_entry_is_a_bot_or_a_check[a-check-with-a-key-it-lacks], tests/adapters/forge/test_automated_review.py::test_a_reviewer_is_named_exactly_one_way_or_refused_at_load[both], tests/adapters/forge/test_automated_review.py::test_a_reviewer_is_named_exactly_one_way_or_refused_at_load[neither]
origin: src/kraft/automated_review.py §Reviewer

## REQ forge-task-config-is-per-target

A forge task's `config` SHALL take only the keys of its own target, and a
target with none SHALL take no `config`. A key another target takes SHALL be
refused when it has a value other than null or false, and dropped when it is
null or false. Any other key SHALL be refused.
enforced-by: tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[the-review-waits-own], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[another-targets-key], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[another-targets-clear], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[a-typo-even-unset], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[a-typo-even-null], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[empty-on-a-pipeline-wait], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[a-target-with-none], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[a-target-with-none-cleared], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[zero-is-not-false], tests/templates/test_forge_config.py::test_a_forge_tasks_config_takes_its_targets_keys[an-unknown-key-on-a-target-with-none]
origin: src/kraft/templates/models.py §ForgeTask

## REQ flat-forge-keys-read-as-config

A forge task's flat `reviewers`, `watch_ci`, `pipeline` and `wait.grace_period`
SHALL be read as the same key under `config`. In an item's stored snapshot, one
holding the value every snapshot dumped when unset SHALL be dropped, and none
SHALL warn. A flat key beside the same key under `config` in one mapping SHALL
be refused. Every layer a chain is resolved from, the instance's, an add-on's,
a child add-on's and an extending chain's `overrides:`, SHALL be read in that
form before layers merge, and a file read in the flat form SHALL warn once,
naming the file and the key's path. A one-off chain SHALL be stored in that
form when filed, and a retry's flat key SHALL be merged into the task's `config`.
enforced-by: tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[reviewers-null-as-written], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[reviewers-null-stored], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[reviewers-empty-stored], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[watch-ci-false-as-written], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[defaults-stored], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[grace-period], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[grace-period-alone], tests/templates/test_forge_config.py::test_lift_config_moves_the_flat_keys[an-agent-task-untouched], tests/templates/test_forge_config.py::test_lift_config_puts_config_where_the_first_moved_key_stood, tests/templates/test_forge_config.py::test_a_flat_key_beside_the_same_key_under_config_is_refused[reviewers], tests/templates/test_forge_config.py::test_a_flat_key_beside_the_same_key_under_config_is_refused[grace-period], tests/templates/test_forge_config.py::test_a_stored_snapshot_reads_the_flat_form_silently[v2.6], tests/templates/test_forge_config.py::test_a_stored_snapshot_reads_the_flat_form_silently[main], tests/templates/test_forge_config.py::test_a_stored_snapshot_reads_the_flat_form_silently[before-2.6], tests/templates/test_forge_config.py::test_a_flat_grace_period_reads_beside_a_retired_wait_timeout, tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[flat-reviewers-on-the-review], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[flat-reviewers-on-another-wait], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[flat-beside-config], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[instance-flat-parent], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[instance-flat-child], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[addon-flat-parent], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[addon-flat-child], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[child-addon-flat-parent], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[inherited-chain-flat-child], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[overrides-flat-parent], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[overrides-flat-child], tests/templates/test_library_task_config.py::test_every_layer_is_lifted_before_layers_merge[a-flat-false-clears-an-inherited-true], tests/templates/test_library_task_config.py::test_a_retargeting_child_clears_its_parents_config[cleared], tests/templates/test_library_task_config.py::test_a_retargeting_child_clears_its_parents_config[not-cleared], tests/templates/test_library_task_config.py::test_a_flat_file_warns_naming_the_file_and_the_path, tests/templates/test_forge_config.py::test_the_lift_reaches_every_task_position_and_no_component_name, tests/templates/test_forge_config.py::test_lift_tasks_skips_what_it_cannot_walk[nodes-a-number], tests/templates/test_forge_config.py::test_lift_tasks_skips_what_it_cannot_walk[a-scalar-node], tests/templates/test_forge_config.py::test_lift_tasks_skips_what_it_cannot_walk[overrides-a-list], tests/templates/test_forge_config.py::test_lift_tasks_skips_what_it_cannot_walk[sections-of-the-wrong-type], tests/templates/test_forge_config.py::test_lift_tasks_skips_what_it_cannot_walk[scalar-tasks-and-steps], tests/templates/test_forge_config.py::test_lift_tasks_skips_what_it_cannot_walk[a-scalar-added-node], tests/templates/test_one_off.py::test_prepare_lifts_the_flat_form, tests/templates/test_retry_override.py::test_a_retry_writes_a_pipeline_under_config[flat], tests/templates/test_retry_override.py::test_a_retry_writes_a_pipeline_under_config[under-config], tests/addons/test_review_task_config.py::test_moving_a_component_to_the_config_form_is_no_change
origin: src/kraft/templates/models.py §lift_config

## REQ kraft-saves-templates-in-the-config-form

WHEN Kraft saves a chain or library file, the system SHALL write a flat
forge task key in its `config:` form, keeping the file's block comments and
layout, except in a file that uses YAML anchors, which SHALL be written as
given with a warning. The first save over a file on disk that holds a flat key
SHALL first copy it to `<file>.pre-config`, which SHALL NOT be overwritten; a
save whose copy cannot be made SHALL write the text as given with a warning. A
rewrite that fails SHALL write the text as given with a warning, never refuse
the save. A file Kraft does not save SHALL NOT be rewritten. A publish that
deletes or renames a chain SHALL delete its `<file>.pre-config`, and one whose
apply step fails SHALL rebase the draft on the texts as written, so its retry
is not refused as changed underneath.
enforced-by: tests/test_config_write_template.py::test_a_flat_template_is_saved_in_the_config_form_with_its_comments[a-chain], tests/test_config_write_template.py::test_a_flat_template_is_saved_in_the_config_form_with_its_comments[the-shipped-library-shape], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[backup-unwritable], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[disk-not-utf8], tests/api/test_drafts.py::test_a_failing_apply_hook_answers_500_keeps_the_draft_and_the_retry_succeeds[a-flat-chain], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[no-flat-key], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[flat-on-disk-only], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[anchors], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[merge-key], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[rewrite-fails], tests/test_config_write_template.py::test_a_save_is_never_refused_for_the_lift[new-file], tests/test_config_write_template.py::test_a_second_save_keeps_the_first_backup, tests/api/test_settings_templates.py::test_a_chain_put_answers_the_text_it_wrote, tests/api/test_drafts.py::test_a_renamed_chain_keeps_its_draft_and_publishes_under_the_new_id, tests/api/test_drafts.py::test_an_edit_of_a_flat_library_publishes_the_config_form
origin: src/kraft/config.py §write_template

## REQ watch-ci-is-only-on-a-review-wait-ahead-of-its-ci-wait

IF a task sets `config.watch_ci` and it is not an `mr.automated_review` task in one of
its node's own steps with an `mr.ci` task in a later one of those steps, THEN
the system SHALL refuse the chain at load.
enforced-by: tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[watch-ci-on-another-wait], tests/adapters/forge/test_run_review.py::test_only_the_review_task_names_reviewers[watch-ci-with-no-ci-wait-after-it], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[a-later-step], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[the-same-step], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[an-earlier-step], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[only-in-on-failure], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[only-in-the-fix-loop], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[watching-from-the-fix-loop], tests/adapters/forge/test_run_review.py::test_watch_ci_looks_ahead_to_a_ci_wait_in_its_own_node[in-a-later-node]
origin: src/kraft/templates/models.py §Chain._watch_ci_looks_ahead_to_its_ci_wait

## REQ review-wait-red-pipeline-is-the-ci-wait-s-finding

WHEN an `mr.automated_review` task that sets `config.watch_ci` reads a settled red
pipeline that the CI wait would not first retry as an infrastructure failure,
the system SHALL end the wait failed and report each failed job as a finding of
the node's own `mr.ci` task, with that task's path as its source, so that it
has the fingerprint, the CI-log marking and the recovery of the same red read by
the CI wait.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_a_red_pipeline_the_review_wait_reads_is_the_ci_wait_s_finding, tests/adapters/forge/test_run_watch_ci.py::test_a_red_pipeline_the_review_wait_reads_goes_to_on_failure_first
origin: src/kraft/adapters/forge/run.py §_watch_ci

## REQ review-wait-watching-ci-pushes-first

WHEN an `mr.automated_review` task that sets `config.watch_ci` makes an observation,
the system SHALL first push the item's branch and record the push, and SHALL end
the wait settled, reading neither CI nor the bots, when the merge request is
already merged.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[pending], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[merged], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[push-refused], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[watch-ci-off]
origin: src/kraft/adapters/forge/run.py §_watch_ci

## REQ review-wait-watching-ci-reads-ci-without-acting-on-it

WHILE an `mr.automated_review` task that sets `config.watch_ci` reads the merge
request's pipeline, the system SHALL NOT rebase the branch, retry a job, count
an infrastructure retry, pin a pipeline or record that CI is not configured,
SHALL NOT read it when the repository's `ci_checks` is off, and SHALL leave every
read but a settled red or a confirmed conflict, a read that fails for any reason
but a rate limit included, to the node's CI wait.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[pending], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[green], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[no-pipeline-yet], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[red-for-an-older-head], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[infra-red], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[abandoned], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[read-error], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[ci-checks-off], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[rate-limited], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[watch-ci-off]
origin: src/kraft/adapters/forge/run.py §_watch_ci

## REQ review-wait-watching-ci-ends-on-a-confirmed-conflict

WHEN an `mr.automated_review` task that sets `config.watch_ci` reads a merge request
confirmed to conflict with its base, the system SHALL end the wait settled, not
failed, without reading the bots or writing what they said.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_acts_only_on_a_settled_red_or_a_conflict[conflict], tests/adapters/forge/test_run_watch_ci.py::test_a_wait_cut_short_by_ci_records_no_heard_or_silent_bots[conflict]
origin: src/kraft/adapters/forge/run.py §_watch_ci

## REQ review-wait-cut-short-by-ci-records-no-heard-or-silent-bots

WHEN an `mr.automated_review` task that sets `config.watch_ci` ends on a red pipeline
or a confirmed conflict, the system SHALL NOT record which bots were heard or
silent on that head.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_a_wait_cut_short_by_ci_records_no_heard_or_silent_bots[red], tests/adapters/forge/test_run_watch_ci.py::test_a_wait_cut_short_by_ci_records_no_heard_or_silent_bots[conflict], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[a-member-red], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[a-member-conflict]
origin: src/kraft/adapters/forge/run.py §_watch_ci

## REQ multi-repo-review-wait-watches-every-repository-first

WHERE an item has several repositories and its `mr.automated_review` task sets
`config.watch_ci`, the system SHALL push every repository's branch and read every
repository's pipeline, skipping only those whose merge request merged, before it
reads any bot, and SHALL report a red pipeline there without findings, as the CI
wait does.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[a-member-red], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[the-root-red-behind-a-pending-member], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[a-member-conflict], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[every-pipeline-pending], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[a-merged-member-is-skipped], tests/adapters/forge/test_run_watch_ci.py::test_a_multi_repo_watching_wait_reads_every_repository_before_its_bots[a-pointer-only-root-is-not-read]
origin: src/kraft/adapters/forge/run.py §_watch_ci

## REQ review-wait-watching-ci-counts-its-limit-from-the-push

WHERE an `mr.automated_review` task sets `config.watch_ci`, the system SHALL count the
wait's timeout from when Kraft pushed the head the wait is about, or from that
head's commit time when Kraft has no record of pushing it, and not from the
wait's start.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_s_limit_counts_from_the_push[from-the-push], tests/adapters/forge/test_run_watch_ci.py::test_the_watching_wait_s_limit_counts_from_the_push[from-the-wait-start]
origin: src/kraft/adapters/forge/run.py §_settle_review -- the person, 2026-11-20: "if it didn't post a review after the push in 10 mins, it's done."

## REQ a-stop-on-red-ci-the-review-wait-saw-names-the-ci-wait

WHEN a red pipeline that an `mr.automated_review` task watching CI read stops
its node for a person, the system SHALL name the node's `mr.ci` task and the
pipeline's failed jobs in the stop's reason, and not the review wait.
enforced-by: tests/executor/test_walk_forge_cause.py::test_a_stop_on_red_ci_the_review_wait_saw_names_the_ci_wait[no-fix-loop], tests/executor/test_walk_forge_cause.py::test_a_stop_on_red_ci_the_review_wait_saw_names_the_ci_wait[blind-in-a-fix-loop-node]
origin: src/kraft/executor/walk.py §_named_for_stop

## REQ automated-review-collects-when-a-later-task-reads-it

WHERE a later task of an automated-review task's node declares the
`bot_feedback` input, the system SHALL hold the wait until every named reviewer
has finished with the latest pushed head, then write what the reviewers said for
that task and report the wait settled, whatever they said, unless the wait sets
`config.watch_ci` and a red pipeline or a confirmed conflict ends it first.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_a_wait_cut_short_by_ci_records_no_heard_or_silent_bots[red], tests/adapters/forge/test_run_watch_ci.py::test_a_wait_cut_short_by_ci_records_no_heard_or_silent_bots[conflict], tests/adapters/forge/test_run_review.py::test_the_collect_path_settles_then_hands_on_the_collection[both-settle], tests/adapters/forge/test_run_review.py::test_the_next_check_comes_when_a_bots_grace_period_ends_not_at_the_backoff, tests/adapters/forge/test_run_review.py::test_no_reviewer_named_settles_with_an_empty_collection
origin: config/library.yaml §await_automated_review

## REQ automated-review-settles-a-bot-nothing-reads

WHERE no later task of an automated-review task's node declares the
`bot_feedback` input, or its item has several repositories, the system SHALL
hold the wait for a bot reviewer until every named reviewer has finished with
the latest pushed head, as on the collect path, each repository against its
own head and with its own memory of the reviewers between checks. It SHALL then report actionable each bot's
unresolved threads, a newest review that requests changes when the bot left no
thread, and a check that finished without passing, and clean otherwise, unless the wait sets
`config.watch_ci` and a red pipeline ends it first. A bot's
approval SHALL count as its activity. The wait's timeout SHALL settle it the
same way, and SHALL NOT stop the item for human action, unless a named check is
still unfinished then: that SHALL stop for human action, as a check alone does.
On a multi-repo item, the findings SHALL reach the node's recovery as a
single-repo item's do, each naming its path from the item's own checkout,
or the member it was read on when it has no path. For a bot with replies on, a
`COMMENTED` review whose body is blank and whose comments all answer another
comment SHALL NOT be its review of the head.
enforced-by: tests/adapters/forge/test_run_watch_ci.py::test_a_red_pipeline_the_review_wait_reads_is_the_ci_wait_s_finding, tests/adapters/forge/test_automated_review.py::test_a_reply_only_review_is_not_the_bot_s_review_where_kraft_replies[gh-replies-on], tests/adapters/forge/test_automated_review.py::test_a_reply_only_review_is_not_the_bot_s_review_where_kraft_replies[gh-replies-off], tests/adapters/forge/test_automated_review.py::test_a_reply_only_review_is_not_the_bot_s_review_where_kraft_replies[gh-a-changes-requested-reply], tests/adapters/forge/test_run_review.py::test_a_multi_repo_item_s_bot_findings_reach_the_fix_loop_named_from_its_checkout[a-member-s-thread], tests/adapters/forge/test_run_review.py::test_a_multi_repo_item_s_bot_findings_reach_the_fix_loop_named_from_its_checkout[the-root-s-thread], tests/adapters/forge/test_run_review.py::test_kraft_s_own_verdict_names_each_finding_once[a-member-s-pathless-finding], tests/adapters/forge/test_run_review.py::test_a_member_s_check_finding_reaches_the_fix_loop_tagged_with_the_member, tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[thread-fails], tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[quiet-is-clean], tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[changes-requested], tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[summary-unread], tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[silent], tests/adapters/forge/test_run_review.py::test_a_multi_repo_item_settles_each_repository_s_bot_on_its_own_memory[each-settles], tests/adapters/forge/test_run_review.py::test_a_multi_repo_item_settles_each_repository_s_bot_on_its_own_memory[an-unread-repository-keeps-its-memory], tests/adapters/forge/test_run_review.py::test_a_bot_with_nothing_reading_its_feedback_is_settled_then_judged_by_kraft[unfinished-check-stops], tests/adapters/forge/test_run_review.py::test_kraft_s_own_verdict_names_each_finding_once[file-without-line], tests/adapters/forge/test_run_review.py::test_kraft_s_own_verdict_names_each_finding_once[changes-requested-with-threads], tests/adapters/forge/test_reviewer_feedback.py::test_reviewer_feedback_reads[glab-bot-approved]
origin: src/kraft/adapters/forge/run.py §_verdict -- Omid, 2026-10-29: a GitLab bot that only comments never approves, so on a chain without the triage step every item waited out the 30 minutes and stopped. Support every bot configuration; a bot silent until the timeout means carry on.

## REQ automated-review-names-a-bot-that-never-reviews

WHEN an automated-review wait settles, the system SHALL record once per pushed
head which bot reviewers were active since the push and which never posted. `kraft admin
doctor` SHALL name, as a warning, a bot that has never posted in a repository
across its reviews of at least three items while that repository's newest
review still waits for it.
enforced-by: tests/adapters/forge/test_run_review.py::test_a_settled_review_records_which_bots_were_heard[heard], tests/adapters/forge/test_run_review.py::test_a_settled_review_records_which_bots_were_heard[never-posted], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[three-items], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[more-than-three], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[heard-once-before], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[heard-last], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[only-two-items], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[one-item-three-heads], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[a-member-apart], tests/adapters/forge/test_settle.py::test_a_bot_is_named_only_when_it_never_posted_in_a_repository_across_items[since-corrected], tests/cli/test_doctor_repos.py::test_doctor_names_a_review_bot_that_may_not_be_reviewing[silent-on-three-items], tests/cli/test_doctor_repos.py::test_doctor_names_a_review_bot_that_may_not_be_reviewing[silent-on-two], tests/cli/test_doctor_repos.py::test_doctor_skips_the_review_bots_row_on_a_server_without_its_route, tests/adapters/forge/test_run_review.py::test_a_multi_repo_item_settles_each_repository_s_bot_on_its_own_memory[each-settles]
origin: src/kraft/adapters/forge/settle.py §silent_runs -- Omid, 2026-10-29: a misspelled bot login, or a config without the triage step, went unnoticed while items ran; a bot that posts only on findings is silent on clean code, but one that never posts across several items is not reviewing.

## REQ automated-review-timeout-settles-the-collect-path

WHEN an automated-review task on its collect path reaches its timeout, the
system SHALL settle the wait with whatever was collected, record the timeout in
the wait's events, and SHALL NOT stop the item for human action.
enforced-by: tests/adapters/forge/test_run_review.py::test_the_collect_path_settles_then_hands_on_the_collection[silent-until-timeout], tests/adapters/forge/test_run_review.py::test_the_collect_path_settles_then_hands_on_the_collection[deadline-crossed-between-reads]
origin: config/library.yaml §await_automated_review

## REQ default-post-draft-flow-is-ordered

The default chain SHALL create a draft merge request, run any declared
automated-review task, decide with a triage step which of the review bots'
feedback needs a change, then await CI, address CI failures and the feedback
that does, produce a work-item summary and review, and then request final-gate
approval. After approval, it SHALL mark the merge request ready, await external
approval, and merge.
enforced-by: tests/api/test_default_chain_walk.py::test_approving_every_gate_through_the_api_walks_the_default_chain_to_post_merge_ci, tests/templates/test_publication_chain_order.py::test_the_seeded_default_chain_publishes_in_the_required_order

## REQ default-review-wait-settings-stay-on-its-node

The default chain's review wait SHALL watch CI with a 10-minute cap, and its fix
loop SHALL be allowed to start early, both set on the library node
`post_draft_feedback`, while the library task `await_automated_review` SHALL
keep `config.watch_ci` off and its 30-minute cap.
enforced-by: tests/templates/test_library.py::test_the_default_review_wait_settings_stay_on_its_node
origin: config/library.yaml §post_draft_feedback

## REQ post-draft-feedback-uses-node-recovery-controls

CI failures in the post-draft flow SHALL enter that execution node's recovery
or fix-loop controls. Review-bot feedback SHALL enter the fix loop only as the
findings of the triage step, and not the node's `on_failure`. After a
successful repair, the system SHALL resynchronize the draft merge request and
remeasure the node. A reply round whose measurement fails SHALL take the node's
`on_failure` while its recovery is unspent.
enforced-by: tests/adapters/forge/test_run_review.py::test_a_triaged_bot_comment_reaches_the_fix_loop[flagged], tests/adapters/forge/test_run_review.py::test_a_triaged_bot_comment_reaches_the_fix_loop[declined], tests/adapters/forge/test_run_review.py::test_a_triaged_bot_comment_reaches_the_fix_loop[flagged-after-a-ci-repair], tests/test_waits.py::test_actionable_automated_review_is_repaired_resynced_and_remeasured[on_failure], tests/test_waits.py::test_actionable_automated_review_is_repaired_resynced_and_remeasured[fix_loop]

## REQ missing-external-approval-is-normal-pending-state

The absence of required external merge-request approval SHALL be a normal
pending condition, not a failure. It SHALL NOT prevent the work-item summary,
review, or final gate from occurring before the approval wait begins.
enforced-by: tests/adapters/forge/test_waits.py::test_missing_external_approval_is_pending_not_a_failure[missing-approval-waits], tests/adapters/forge/test_waits.py::test_missing_external_approval_is_pending_not_a_failure[approved], tests/adapters/forge/test_waits.py::test_merge_waits_for_a_missing_approval_instead_of_failing, tests/api/test_default_chain_walk.py::test_approving_every_gate_through_the_api_walks_the_default_chain_to_post_merge_ci

## REQ child-merge-precedes-parent-pointer-update

The system SHALL wait for a changed child repository to merge before updating
a workspace root pointer to that child's revision.
enforced-by: tests/templates/test_workspace_publication.py::test_child_merge_precedes_workspace_pointer_update[workspace], tests/templates/test_workspace_publication.py::test_child_merge_precedes_workspace_pointer_update[filed-before-workspaces], tests/templates/test_workspace_publication.py::test_root_mr_not_ready_until_child_mrs_have_merged, tests/templates/test_workspace_publication.py::test_the_pointer_bump_moves_only_merged_members_and_to_what_merged[clean-index], tests/templates/test_workspace_publication.py::test_the_pointer_bump_moves_only_merged_members_and_to_what_merged[an-unrelated-file-staged]

## REQ root-source-draft-merge-request-may-run-early

When a workspace work item changes root source and child repositories, the
system MAY create a draft root merge request before the child merge requests
merge so root CI can run.
enforced-by: tests/templates/test_workspace_publication.py::test_root_mr_not_ready_until_child_mrs_have_merged

## REQ root-source-merge-request-readiness-waits-for-child-merges

When a workspace work item changes root source and child repositories, the
system SHALL NOT mark the root merge request ready until the child merge
requests have merged and the root contains their final pointer revisions.
enforced-by: tests/templates/test_workspace_publication.py::test_root_mr_not_ready_until_child_mrs_have_merged, tests/templates/test_workspace_publication.py::test_a_root_merge_request_awaits_its_own_approval_then_merges_then_the_item_completes

## REQ blocked-child-merge-leaves-parent-unchanged

When a child merge request is rejected, blocked, or fails to merge, the system
SHALL leave its workspace root pointer unchanged and require human action.
enforced-by: tests/templates/test_workspace_publication.py::test_blocked_child_merge_leaves_the_root_unchanged[root-with-source-awaiting-approval], tests/templates/test_workspace_publication.py::test_blocked_child_merge_leaves_the_root_unchanged[pointer-only-root-refused], tests/templates/test_workspace_publication.py::test_blocked_child_merge_leaves_the_root_unchanged[one-member-landed]

## REQ template-policy-may-replace-operational-defaults

Template policy overrides MAY replace operational defaults, including timeouts
and retry or wait timing, in either direction; the reply limits
(`reply_cap_per_thread`, `reply_rounds_per_head`, `reply_timeout_minutes`) are
operational numbers too, with code defaults.
enforced-by: tests/test_policy.py::test_template_policy_may_replace_operational_defaults_either_direction, tests/test_policy_reply_limits.py::test_the_reply_keys_have_code_defaults[a-default-moves-it], tests/test_policy_reply_limits.py::test_an_override_above_the_administrator_maximum_is_refused[reply-cap], tests/executor/test_policy_enforcement.py::test_a_fix_loops_bounds_come_from_its_nodes_policy[v1-policy-replaces-it], tests/executor/test_policy_enforcement.py::test_the_fix_loop_counts_under_the_bounds_its_node_policy_resolves

## REQ work-item-policy-may-exceed-default-ceilings-within-admin-maximum

An operator editing a work item MAY raise a normal policy ceiling for that work
item, but SHALL NOT exceed an explicitly configured administrator maximum.
enforced-by: tests/test_policy.py::test_work_item_policy_may_exceed_default_within_admin_maximum, tests/api/test_item_policy.py::test_intake_and_a_patch_set_the_items_own_override, tests/api/test_item_policy.py::test_intake_refuses_an_override_naming_the_field[attempts-over-maximum], tests/api/test_item_policy.py::test_a_patch_refuses_an_override_naming_the_field_and_keeps_the_old_one[attempts-over-maximum], tests/templates/test_item_policy.py::test_an_override_past_its_bounds_is_refused_naming_the_field[attempts-over-maximum], tests/templates/test_item_policy.py::test_an_items_safety_value_only_tightens_whatever_it_lands_on[allowlist-wider-than-the-ceiling-intersects], tests/executor/test_policy_enforcement.py::test_an_items_own_node_cap_binds_that_nodes_fix_loop, tests/api/test_item_policy.py::test_the_older_node_override_door_is_held_to_the_same_maxima[intake-attempts], tests/api/test_item_policy.py::test_the_older_node_override_door_is_held_to_the_same_maxima[patch-wall-clock], tests/executor/test_reply_round_sequences.py::test_a_red_pipeline_in_a_reply_round_takes_the_node_s_recovery
origin: src/kraft/templates/models.py §MaterializedChain.with_item_policy -- the check every door that sets a work item's own override makes (`POST /work-items`, `PATCH /work-items/{id}`, a chain switch), by `ResolvedChain.check_scopes`, the engine every layer resolves through. A PATCH on a running or waiting item binds from the next node entered (`walk.walk_node` re-reads the row) and the next observation of a wait (`waits.observe` rebounds an open wait).

## REQ policy-override-rules-are-field-specific

The system SHALL apply field-specific restriction rules to policy overrides and
SHALL NOT treat policy overrides as an unrestricted generic merge.
enforced-by: tests/test_policy.py::test_policy_override_rejects_unknown_fields_field_specifically, tests/test_policy.py::test_template_policy_cannot_widen_allowed_tools, tests/test_policy.py::test_template_policy_may_replace_operational_defaults_either_direction, tests/test_policy.py::test_a_policy_refusal_names_the_field_it_refused[allowed_tools], tests/test_policy.py::test_a_task_scope_override_refuses_the_loop_bounds, tests/templates/test_policy_scopes.py::test_a_scope_without_a_fix_loop_refuses_the_loop_bounds_at_load[step-max_attempts], tests/templates/test_policy_scopes.py::test_a_scope_without_a_fix_loop_refuses_the_loop_bounds_at_load[gate-timeout_minutes], tests/templates/test_item_policy.py::test_an_override_cannot_change_structure[changes-a-node-kind], tests/templates/test_item_policy.py::test_an_override_cannot_change_structure[loop-bound-on-a-task]

## REQ template-lint-reports-library-validity

`GET /templates/lint` SHALL validate the complete installed template library
and report all parse, resolution, schema, reference, and identifier errors
without writing or reloading configuration.
enforced-by: tests/api/test_templates_inspection.py::test_lint_reports_all_library_errors_without_writing, tests/api/test_templates_inspection.py::test_lint_reports_an_unreadable_library_file_as_an_issue, tests/api/test_templates_inspection.py::test_lint_of_the_installed_library_is_clean
origin: src/kraft/templates/library.py §TemplateLibrary.lint_dir -- reads the installed directory into a scratch library, never into the daemon's `st.library`. A bad `library.yaml` is one issue: nothing can be resolved against it.

## REQ resolved-template-api-shows-saved-chain

`GET /templates/chains/{id}/resolved` SHALL return the fully resolved configuration of
a saved chain, before per-work-item materialization.
enforced-by: tests/api/test_templates_inspection.py::test_resolved_shows_a_saved_chain_expanded_and_not_materialized, tests/api/test_templates_inspection.py::test_resolved_of_a_chain_that_is_not_served_is_refused[unknown-chain], tests/api/test_templates_inspection.py::test_with_no_library_loaded_the_library_reads_are_503

## REQ resolve-api-supports-candidate-and-library-input

`POST /templates/resolve` SHALL resolve a single unsaved candidate chain
against the installed library and SHALL also resolve a complete unsaved
template library in isolation, without writing either input to disk.
enforced-by: tests/api/test_templates_inspection.py::test_resolve_candidate_uses_installed_library_without_writing, tests/api/test_templates_inspection.py::test_resolve_a_complete_library_in_isolation_without_writing, tests/api/test_templates_inspection.py::test_a_candidate_that_does_not_resolve_is_reported_not_raised, tests/api/test_templates_inspection.py::test_with_no_library_loaded_the_library_reads_are_503

## REQ resolved-template-is-deterministic

A resolved-template response SHALL represent inheritance and component
expansion only; attachment-driven gate satisfaction and other per-work-item
materialization SHALL remain separate.
enforced-by: tests/templates/test_materialization.py::test_resolution_is_expansion_only_and_repeatable

## REQ template-cli-exposes-lint-and-resolved-output

`kraft admin templates lint` SHALL lint the installed template library and exit
non-zero when errors exist. `kraft admin templates show <id> --resolved` SHALL
print a selected chain's resolved configuration.
enforced-by: tests/cli/test_admin.py::test_admin_templates_lint_of_a_clean_library_exits_0, tests/cli/test_admin.py::test_admin_templates_lint_prints_each_error_and_exits_1, tests/cli/test_admin.py::test_admin_templates_show_resolved_prints_the_expanded_chain

## REQ config-check-is-a-dry-run-of-the-save

`POST /templates/check` SHALL report the issues saving the given text as the
named config file would refuse it for, each with a 1-based line and column
against the given text, and SHALL write nothing.
enforced-by: tests/api/test_check.py::test_issue_positions_are_computed_against_the_buffer, tests/api/test_config_check.py::test_checking_writes_nothing, tests/api/test_check.py::test_the_check_and_the_chain_save_agree
origin: src/kraft/api/routes/check.py

## REQ template-cli-lint-dir-is-offline

`kraft admin templates lint --dir PATH` SHALL lint the template directory at
`PATH` in-process, without a network call or reading `$KRAFT_HOME`, and SHALL
print the same report shape and exit non-zero on any error, same as the
server-backed form.
enforced-by: tests/cli/test_admin.py::test_admin_templates_lint_dir_reads_the_shipped_library_with_no_server, tests/cli/test_admin.py::test_admin_templates_lint_dir_of_a_broken_fixture_names_the_error_and_exits_1
origin: src/kraft/cli/templates.py §_lint_dir_report -- calls `TemplateLibrary.lint_dir` directly, the same call `GET /templates/lint` makes, but with no `skills_dir` (an installed skills overlay is that instance's, not a bare directory's) and no `instance_policy` (that instance's `policy.yaml` ceilings), so a chain that only fails one of those two checks will show clean here where the server route would flag it.

## REQ template-library-api-lists-its-components

`GET /templates/library` SHALL list every component the loaded library
declares, local and from installed add-ons, each with its add-on or null, its
definition as written, the chains that use it, and the lint issues that name it. `PUT /templates/library` SHALL refuse, writing nothing, a
library that would stop any chain that resolves now from resolving.
enforced-by: tests/api/test_templates_library.py::test_the_library_lists_every_component_with_the_chains_that_use_it, tests/api/test_templates_library.py::test_a_lint_issue_is_listed_on_the_component_it_names, tests/api/test_templates_library.py::test_a_library_save_that_breaks_a_chain_is_refused_and_writes_nothing, tests/api/test_templates_library.py::test_a_library_save_is_written_verbatim_and_live, tests/api/test_templates_inspection.py::test_with_no_library_loaded_the_library_reads_are_503, tests/api/test_addon_content.py::test_addon_entries_carry_their_addon
origin: src/kraft/templates/catalogue.py §components -- built from the daemon's loaded `st.library` and its own `lint`, never a second parse; `TemplateLibrary.references` records what each chain's `extends` expansion actually follows. Kraft-6xkkm.

## REQ template-cli-lists-library-components

`kraft admin templates library` SHALL print every library component, local
and from installed add-ons, with its kind, the chains that use it and, for an
add-on's, the add-on it comes from, and `kraft admin templates library <id>`
one component's definition.
enforced-by: tests/cli/test_admin_templates_library.py::test_the_table_lists_each_component_its_kind_and_the_chains_using_it, tests/cli/test_admin_templates_library.py::test_one_component_prints_its_definition_and_users, tests/cli/test_admin_templates_library.py::test_an_addons_chain_and_components_name_their_addon

## REQ chain-routes-are-their-own-namespace

A saved chain SHALL be read, saved and resolved under `/templates/chains/{id}`,
so that no chain id can shadow the library or an inspection route and none is
reserved; a qualified id (`release:ship`) names an add-on's chain, which the
routes read and refuse to write (409). The pre-1.0 flat `/templates/{id}`
paths SHALL NOT remain as aliases.
enforced-by: tests/api/test_addon_content.py::test_saving_an_addon_entry_answers_409[put-chain], tests/api/test_settings_templates.py::test_a_chain_may_take_the_name_of_a_templates_route[library], tests/api/test_settings_templates.py::test_a_chain_may_take_the_name_of_a_templates_route[lint], tests/api/test_settings_templates.py::test_the_pre_ruling_204_chain_paths_are_gone
origin: src/kraft/api/routes/settings.py §get_template -- before 1.0 so the break happens once.

## REQ harness-api-lists-and-guards-profiles

`GET /harnesses/profiles` SHALL list every `harnesses.yaml` profile with its
provider, executable, enabled flag and defaults, and the library tasks and
chains that select it; `GET /harnesses/providers` each provider package's
capability surface. `PUT /harnesses/profiles/{id}` SHALL save one profile only
through the loader's own parse, and SHALL refuse, writing nothing, a profile
that would stop an agent task of a chain that resolves now from launching.
Profiles and providers SHALL each live under their own prefix, so no profile id
is reserved, and the flat `/harnesses/{id}` paths SHALL NOT remain.
enforced-by: tests/api/test_harnesses.py::test_a_profile_may_take_the_name_of_a_harnesses_route[providers], tests/api/test_harnesses.py::test_the_flat_profile_paths_are_gone[get-/api/harnesses/claude], tests/api/test_harnesses.py::test_every_profile_is_listed_with_the_library_tasks_and_chains_selecting_it, tests/api/test_harnesses.py::test_providers_are_each_packages_capability_surface, tests/api/test_harnesses.py::test_a_save_the_loader_refuses_is_refused_and_writes_nothing[bad-value], tests/api/test_harnesses.py::test_a_save_that_stops_a_chain_launching_is_refused[disabled], tests/api/test_harnesses.py::test_a_provider_change_the_selecting_task_cannot_run_on_is_refused, tests/api/test_harnesses.py::test_a_chain_already_unlaunchable_does_not_block_an_unrelated_save, tests/api/test_harnesses.py::test_a_profile_save_is_written_and_read_back
origin: src/kraft/api/routes/harnesses.py §put_harness -- `HarnessProfileTable.from_mapping` is `from_yaml`'s parse, and `agent.select_profile` is the rule a launch applies. Kraft-archr.

## REQ harness-cli-lists-profiles

`kraft admin harnesses` SHALL print every harness profile with its provider and
the library tasks that select it, and `kraft admin harnesses <id>` one profile's
settings and users.
enforced-by: tests/cli/test_admin_harnesses.py::test_the_table_lists_each_profile_its_provider_and_the_tasks_using_it, tests/cli/test_admin_harnesses.py::test_one_profile_prints_its_settings_and_users

## REQ merge-train-is-detected-from-the-forge

WHEN the merge node asks the forge to merge, the system SHALL read from the
forge, on every entry, whether the base branch merges through a merge train or
merge queue, and SHALL NOT need a per-repository setting for it. A GitLab
project is a train project only when both `merge_trains_enabled` and
`merge_pipelines_enabled` are true; a GitHub repository only when the base
branch has a merge queue. A field the forge does not carry, or a read it
refuses with a 403 or a 404, SHALL read as no train, and the merge node SHALL
then behave as it does without one.
enforced-by: tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[no-train-field-absent], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[no-train-403], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[no-train-disabled], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[no-train-without-merged-results-pipelines], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[no-train-car-endpoint-403], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[queued-fresh], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-queue], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[queued], tests/adapters/forge/test_gh_queue.py::test_merge_queue_asks_for_the_base_branch_queue_of_this_pull_request, tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[no-queue-unchanged], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[train-state-logged]
origin: src/kraft/adapters/forge/glab.py §merge_queue -- the merge-train recovery design: trains and queues are detected from the forge, never configured, and a repository without one must not change.

## REQ an-unreadable-merge-queue-is-not-a-drop

IF the forge's merge train or queue cannot be read -- the GitLab project read
included, unless it answers 403 or 404 -- THEN the merge node SHALL keep
waiting for the merge to land and SHALL NOT read the failure as a drop, as no
queue, or as a merge.
enforced-by: tests/adapters/forge/test_glab_train.py::test_merge_queue_does_not_read_a_failed_call_as_a_drop[500-7], tests/adapters/forge/test_glab_train.py::test_merge_queue_does_not_read_a_failed_call_as_a_drop[network-7], tests/adapters/forge/test_glab_train.py::test_merge_queue_does_not_read_a_failed_call_as_a_drop[timeout-7], tests/adapters/forge/test_gh_queue.py::test_merge_queue_does_not_read_a_failed_call_as_no_queue_or_a_drop[graphql-502], tests/adapters/forge/test_gh_queue.py::test_merge_queue_does_not_read_a_failed_call_as_no_queue_or_a_drop[graphql-exit-1], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[queue-unreadable], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge_queue-500], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge_queue-network], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge_queue-timeout], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge_queue-unparseable], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge_queue-not-the-project]
origin: src/kraft/adapters/forge/run.py §_run_one -- an outage of the train API says nothing about the merge, and stopping an item for it would be a regression for every repository whose forge hiccups.

## REQ merge-queues-through-the-train-with-the-reviewed-head

WHERE the project merges through a GitLab merge train, the system SHALL add the
merge request to the train through the merge-train API with the reviewed head's
sha. WHERE the project read says plainly that it does not -- the train
fields absent or false, or a 403 or 404 -- the system SHALL ask for the merge
with the merge PUT (`PUT .../merge`), which on a GitLab older than 19.1 could skip a train and
so is not used on a train project. IF the project read fails any other way (a
5xx, a dead network, a timeout, an answer that is not the project), THEN the
merge SHALL fail with that error, and SHALL NOT fall back.
enforced-by: tests/adapters/forge/test_glab_train.py::test_merge_on_a_train_project_posts_to_the_train_with_the_reviewed_sha, tests/adapters/forge/test_glab_train.py::test_merge_off_a_train_project_still_puts_the_merge[fields-absent], tests/adapters/forge/test_glab_train.py::test_merge_off_a_train_project_still_puts_the_merge[off], tests/adapters/forge/test_glab_train.py::test_merge_off_a_train_project_still_puts_the_merge[404], tests/adapters/forge/test_glab_train.py::test_merge_off_a_train_project_still_puts_the_merge[403], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge-500], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge-network], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge-timeout], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge-unparseable], tests/adapters/forge/test_glab_train.py::test_a_project_read_that_failed_is_not_read_as_no_train[merge-not-the-project]
origin: src/kraft/adapters/forge/glab.py §_train_enabled -- an API blip failing the merge node costs a retry; reading it as no train could merge round the train unseen.

## REQ github-blames-only-the-current-queue-entrys-failed-run

WHEN GitHub removed a pull request from the merge queue, the system SHALL blame
only a failed merge-group run of that pull request, for the base branch, that
was created after its latest enqueue and is its newest run, and SHALL NOT
blame a run of an earlier drop, a run of another pull request or another base,
a run that did not fail, or a failed run GitHub has since rebuilt -- whether
the rebuild went green, is still running or was cancelled.
enforced-by: tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[stale-failed-run-from-an-earlier-drop], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[stale-removal-from-an-earlier-drop], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[the-failed-run-of-the-latest-entry], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[the-failed-run], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[newest], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-another-pull-request-sharing-the-prefix], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-another-base], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-a-green-run], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[failed-run-rebuilt-green-then-removed-by-hand], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[failed-run-rebuilt-green-no-removal-yet], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-a-failed-run-since-rebuilt-green], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-a-run-still-running], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[a-timed-out-run], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-a-cancelled-run]
origin: src/kraft/adapters/forge/gh.py §merge_queue -- a stale failed run would send the repair agent after a failure the code no longer has.

## REQ github-a-checks-failure-reason-is-code-without-a-run

WHEN GitHub removed a pull request from the merge queue with no failed
merge-group run to blame -- its checks run outside GitHub Actions -- and the
removal reason names failed or timed-out checks or CI, the system SHALL read
the drop's cause as `code`, with that reason as its one finding. A reason that
names none of them SHALL stay `other`; a word merely containing one, or one of
them that does not say the checks or CI failed or timed out, SHALL NOT count.
enforced-by: tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-actions-run-checks-failed], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-actions-run-ci-failed], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-actions-run-timed-out], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-actions-run-timeout], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-by-hand], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-words-containing-ci], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-statuses-of-something-else], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-a-green-run], tests/adapters/forge/test_gh_queue.py::test_merge_queue_blames_the_failed_merge_group_run_of_this_pull_request[not-a-run-of-the-branch-itself], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[conflict-clean-rebase], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-by-a-bot], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-a-bot-named-ci], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-to-check-something], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[not-a-checks-reason-failed-to-merge], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-actions-run-enum-failed-checks], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[no-actions-run-enum-checks-timed-out]
origin: src/kraft/adapters/forge/gh.py §_CHECKS_FAILED -- the merge-train recovery design, §1: a repository whose CI is not on Actions must still get a repair for red checks.

## REQ a-drop-with-no-reason-yet-is-read-again

IF the merge train or queue no longer holds the merge request and the forge has
recorded no reason for it yet -- no GitLab system note newer than its latest
note that it joined the train, no GitHub removal event newer than the latest
enqueue -- THEN the merge node SHALL keep waiting, record
no drop, and read it again at the next observation, bounded by the merge wait's
own timeout. A removal the forge did record for a person SHALL stop at once.
enforced-by: tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[no-reason-recorded-yet], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[removed-by-person], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[no-note-yet], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[dropped-no-removal-event-yet], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[stale-removal-from-an-earlier-drop], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[stale-removal-before-started], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[stale-removal-before-added], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[stale-removal-before-auto-add], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[this-entry-s-removal-after-its-enqueue]
origin: src/kraft/adapters/forge/run.py §_merge_dropped -- GitLab writes its note, and GitHub its removal event or the merge, a moment after the entry goes: a premature `other` would stop the item for good.

## REQ a-merge-drop-is-recorded-with-its-cause

WHEN the forge drops a merge request Kraft asked to merge, the system SHALL
record a `merge_queue_dropped` event carrying the cause (`code`, `conflict`,
`not_added`, `infra` or `other`), the forge's reason, the failed jobs, the
pipeline URL and the head, and SHALL read the drop even after Kraft restarted.
enforced-by: tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[code-red], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[conflict-clean-rebase], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[never-added], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[queued-then-dropped], tests/adapters/forge/test_run_merge_queue.py::test_a_drop_is_seen_after_a_restart_of_the_wait_reader, tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[not-mergeable-has-conflicts], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[not-mergeable-conflict-status], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[removal-with-no-reason-and-a-failed-run]
origin: src/kraft/adapters/forge/run.py §_merge_dropped

## REQ merge-rejection-restarts-from-its-declared-node

WHEN the merge train or queue drops a merge request for its code, for a
conflict with the target, or because it never reached the train, and the merge
node declares `on_merge_rejected`, the system SHALL run the node's repair where
the code needs one, then restart the chain at the declared `restart_from`,
which SHALL name an earlier execution node, and one before the chain's first
`chain_finalized` gate when that gate comes before the merge node. A node that
declares `on_merge_rejected` SHALL NOT also declare a `fix_loop`, nor an
`on_failure` -- on the node, on one of its steps or on one of its tasks -- that
is not `read_only` throughout. The
repair's commit SHALL be read on the item's branch, which the merge pushes, not
at `HEAD`. The default chain SHALL declare `merge_request_feedback`.
enforced-by: tests/executor/test_merge_rejection.py::test_a_code_drop_runs_the_repair_and_rewinds_with_gates_reopened[commits], tests/executor/test_merge_rejection.py::test_a_code_drop_runs_the_repair_and_rewinds_with_gates_reopened[leaves-head-behind], tests/executor/test_merge_rejection.py::test_a_clean_conflict_rebase_rewinds_without_an_agent_and_reopens_gates[plain], tests/executor/test_default_chain.py::test_default_chain_rewinds_a_train_drop_through_final_review, tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[merge-rejected-missing], tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[merge-rejected-gate], tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[merge-rejected-later], tests/templates/test_failure_controls.py::test_a_restart_target_must_be_this_or_an_earlier_execution_node[merge-rejected-itself], tests/templates/test_failure_controls.py::test_a_backward_restart_target_is_accepted[merge-rejected-earlier], tests/templates/test_failure_controls.py::test_a_merge_rejection_policy_needs_a_merge_in_its_own_node[no-forge-task], tests/templates/test_failure_controls.py::test_a_merge_rejection_policy_needs_a_merge_in_its_own_node[another-forge-target], tests/templates/test_failure_controls.py::test_a_merge_rejection_policy_needs_a_merge_in_its_own_node[only-in-a-recovery-plan], tests/templates/test_materialization.py::test_a_skip_that_orphans_a_restart_target_repoints_or_clears_it[merge-rejection-restart], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_must_pass_the_final_gate_and_only_the_repair_answers[restart-after-the-final-gate], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_must_pass_the_final_gate_and_only_the_repair_answers[with-a-fix-loop], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_must_pass_the_final_gate_and_only_the_repair_answers[with-node-on-failure], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_must_pass_the_final_gate_and_only_the_repair_answers[with-step-on-failure], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_must_pass_the_final_gate_and_only_the_repair_answers[with-task-on-failure], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_must_pass_the_final_gate_and_only_the_repair_answers[with-one-step-of-on-failure-writing], tests/templates/test_failure_controls.py::test_a_merge_rejection_rewind_from_before_the_final_gate_is_accepted, tests/templates/test_failure_controls.py::test_a_read_only_on_failure_may_share_a_node_with_on_merge_rejected[node], tests/templates/test_failure_controls.py::test_a_read_only_on_failure_may_share_a_node_with_on_merge_rejected[every-step], tests/templates/test_failure_controls.py::test_a_read_only_on_failure_may_share_a_node_with_on_merge_rejected[step], tests/templates/test_failure_controls.py::test_a_read_only_on_failure_may_share_a_node_with_on_merge_rejected[task]
origin: src/kraft/executor/walk.py §_repair_merge_rejection -- a rewind that starts past the final gate, or a fix cycle or a handler that can commit on the merge node, would merge an agent's commit no person saw. Skipping the named node at intake repoints `restart_from` to the nearest earlier kept execution node, or drops the policy when none is left.

## REQ merge-rejection-reopens-approved-gates

WHEN a merge rejection restarts the chain, the system SHALL reopen every
approved gate between `restart_from` and the merge node, with the reason
`merge_rejected`, after a repair's commit and after a conflict that Kraft's
own rebase cleared alike, so the repaired head is approved again before it is
queued. A gate before `restart_from` SHALL keep its approval.
enforced-by: tests/executor/test_merge_rejection.py::test_a_code_drop_runs_the_repair_and_rewinds_with_gates_reopened[commits], tests/executor/test_merge_rejection.py::test_a_clean_conflict_rebase_rewinds_without_an_agent_and_reopens_gates[plain], tests/executor/test_merge_rejection.py::test_a_clean_conflict_rebase_rewinds_without_an_agent_and_reopens_gates[the-node-declares-on-base-changed], tests/executor/test_merge_rejection.py::test_a_clean_conflict_rebase_rewinds_without_an_agent_and_reopens_gates[two-gates], tests/executor/test_default_chain.py::test_default_chain_rewinds_a_train_drop_through_final_review
origin: src/kraft/executor/walk.py §run_once -- the owner's anti-goal: code an agent wrote must not reach the target branch without being seen at `final_review`. A clean rebase reopens too, since the rewound span's own fix loops can commit before any gate sees the head again.

## REQ a-repair-that-stops-after-committing-holds-the-item-at-restart-from

IF the merge-rejection repair changed the head and then did not finish, whether
it asked a question, failed, was paused or ran out of budget, or the rewind's
wall clock ran out meanwhile, THEN the system SHALL reopen the approved gates
between `restart_from` and the merge node and hold the item at `restart_from`,
so that whatever resumes it walks back through them and never merges the
repair's commit unseen.
enforced-by: tests/executor/test_merge_rejection.py::test_a_stop_after_the_repair_committed_holds_the_item_at_restart_from[question-after-commit], tests/executor/test_merge_rejection.py::test_a_stop_after_the_repair_committed_holds_the_item_at_restart_from[failed-after-commit], tests/executor/test_merge_rejection.py::test_a_stop_after_the_repair_committed_holds_the_item_at_restart_from[paused-after-commit], tests/executor/test_merge_rejection.py::test_a_stop_after_the_repair_committed_holds_the_item_at_restart_from[budget], tests/executor/test_merge_rejection.py::test_a_rewind_whose_clock_ran_out_during_the_repair_holds_the_item
origin: src/kraft/executor/walk.py §_hold_at_restart

## REQ an-escalation-on-a-merge-node-never-merges-its-commit-in-place

IF an escalation that ran while the item stood on a node declaring
`on_merge_rejected` -- the node's own `escalation` task, or an escalation turn,
Kraft's automatic one or a person's -- moved the item's branch, THEN the system
SHALL NOT run that node again in place: it SHALL rewind to `restart_from` under
the node's merge-rejection cap after a successful `escalation` task, SHALL
otherwise hold the item at `restart_from` with the span's approved gates
reopened, and SHALL start the turn's own self-retry at `restart_from` when it
named a node after it. A branch tip that cannot be read SHALL count as moved,
and an item that ended while the turn ran SHALL be left as it ended.
enforced-by: tests/executor/test_merge_rejection.py::test_a_merge_node_s_escalation_never_merges_its_commit_in_place[commits-and-rewinds], tests/executor/test_merge_rejection.py::test_a_merge_node_s_escalation_never_merges_its_commit_in_place[commits-and-fails], tests/executor/test_merge_rejection.py::test_a_merge_node_s_escalation_never_merges_its_commit_in_place[changes-nothing], tests/executor/test_merge_rejection.py::test_a_merge_node_s_escalation_never_merges_its_commit_in_place[tips-unreadable], tests/executor/test_escalation.py::test_an_escalation_that_commits_on_a_merge_node_sends_it_back_through_review[commits-and-retries], tests/executor/test_escalation.py::test_an_escalation_that_commits_on_a_merge_node_sends_it_back_through_review[commits-and-retries-before-the-hold], tests/executor/test_escalation.py::test_an_escalation_that_commits_on_a_merge_node_sends_it_back_through_review[commits-and-stops], tests/executor/test_escalation.py::test_an_escalation_that_commits_on_a_merge_node_sends_it_back_through_review[changes-nothing], tests/executor/test_escalation.py::test_an_escalation_that_commits_on_a_merge_node_sends_it_back_through_review[tips-unreadable], tests/executor/test_escalation.py::test_an_escalation_that_commits_on_a_merge_node_sends_it_back_through_review[ended-meanwhile], tests/worker/test_reattach_escalation.py::test_a_reattached_turn_on_a_merge_node_is_held_when_it_committed[committed], tests/worker/test_reattach_escalation.py::test_a_reattached_turn_on_a_merge_node_is_held_when_it_committed[changed-nothing], tests/test_escalate.py::test_a_turn_on_a_merge_node_records_its_tips_and_is_told_a_commit_goes_back[a-merge-node], tests/test_escalate.py::test_a_turn_on_a_merge_node_records_its_tips_and_is_told_a_commit_goes_back[a-merge-node-whose-agent-commits], tests/test_escalate.py::test_a_turn_on_a_merge_node_records_its_tips_and_is_told_a_commit_goes_back[any-other-node], tests/store/test_passes.py::test_an_items_span_restart_starts_a_pass_from_its_event_log[a-merge-node-s-escalation-that-committed]
origin: src/kraft/executor/walk.py §hold_after_escalation -- the default chain's `merge` auto-escalates at once on a merge that fails for another reason than a drop, and the turn's commit, retried in place, was pushed and merged with no person seeing it.

## REQ merge-refuses-a-head-final-review-did-not-see

WHEN the chain's first `chain_finalized` gate is approved -- by a person or its
reviewer -- or skipped, the system SHALL record the branch tip in every
checkout a merge could push. A person's approval or skip of that gate SHALL be
refused unless it names the head it was shown (`review_head`) and that head is
still the branch's, so that no commit landing after the diff was read is
recorded as reviewed. IF a checkout's tip is not the head Kraft last pushed
from it (or fetched from the forge into it), THEN that decision SHALL be
refused, naming a retry at the newest node before the gate that pushed it, and
the gate's reviewer's approval SHALL leave the gate to a person, so that no head
the merge request and its CI never saw is approved. IF a tip moved while the gate's reviewer worked,
THEN its approval SHALL leave the gate to a person instead. An agent started
while the gate is pending -- its reviewer, a reply agent, an escalation turn --
SHALL have the tips it starts over recorded. IF a person approves or skips the
gate while such an agent is still at work on it, THEN the system SHALL stop
that agent first, and IF a tip moved since it started, or it recorded none,
SHALL refuse the decision and leave the item paused, so that it records no tip
an agent may have moved unseen; an agent that moved nothing SHALL NOT stand in
its way. Right before an `mr.merge` task asks the forge to
merge, or to queue the merge request again, IF the tip it would push is not the
recorded one -- or the forge refuses to merge the head the call names, or
refuses Kraft's push for commits it did not push, or a later read finds the
forge's head of a merge Kraft asked for is not the recorded one -- THEN the system SHALL NOT push or merge it (a merge still open SHALL be
cancelled; one already merged SHALL stop the item for a person without a
rewind), SHALL hold the item at
the node's `on_merge_rejected.restart_from`, or else at that gate, with the
approved gates between reopened, and SHALL stop for a person naming the
change. Only Kraft's own rewrite of the recorded head with no agent and no
conflict resolved -- a clean rebase, a workspace root's pointer bump to its
merged members -- SHALL move the record. The forge's merge call SHALL name the head it
may merge. An item with no record SHALL merge without the check against it.
enforced-by: tests/executor/test_gates_autoreview.py::test_an_agents_approval_of_the_final_gate_pins_the_head[a-head-kraft-never-pushed], tests/test_reviewed_head.py::test_bring_home_records_the_forges_head_as_pushed[recorded], tests/test_reviewed_head.py::test_bring_home_records_the_forges_head_as_pushed[the-ref-write-fails], tests/test_reviewed_head.py::test_the_retry_an_unpushed_refusal_names_pushes_before_the_final_gate[the-push-before-the-gate], tests/test_reviewed_head.py::test_the_retry_an_unpushed_refusal_names_pushes_before_the_final_gate[only-the-merge-pushed], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[approved-the-final-gate-on-a-commit-after-the-push], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[skipped-the-final-gate-on-a-commit-after-the-push], tests/adapters/forge/test_run_reviewed_head.py::test_the_merge_pushes_only_the_head_the_final_review_approved[the-approved-head-merges], tests/adapters/forge/test_run_reviewed_head.py::test_the_merge_pushes_only_the_head_the_final_review_approved[a-commit-after-the-approval-goes-back-to-the-final-gate], tests/adapters/forge/test_run_reviewed_head.py::test_the_merge_pushes_only_the_head_the_final_review_approved[a-merge-node-holds-it-at-restart-from], tests/adapters/forge/test_run_reviewed_head.py::test_the_merge_pushes_only_the_head_the_final_review_approved[approved-before-the-pin-is-not-checked], tests/adapters/forge/test_run_reviewed_head.py::test_the_merge_pushes_only_the_head_the_final_review_approved[kraft-s-own-clean-rebase-is-repinned-and-merges], tests/adapters/forge/test_run_reviewed_head.py::test_the_merge_pushes_only_the_head_the_final_review_approved[kraft-s-own-rebase-before-the-merge-is-repinned], tests/adapters/forge/test_run_merge_queue.py::test_an_infra_drop_never_queues_a_head_the_final_review_did_not_see_again, tests/templates/test_workspace_publication.py::test_a_workspace_merges_only_what_the_final_review_approved[as-approved], tests/templates/test_workspace_publication.py::test_a_workspace_merges_only_what_the_final_review_approved[a-member-changed-after], tests/templates/test_workspace_publication.py::test_a_workspace_merges_only_what_the_final_review_approved[the-root-changed-after], tests/templates/test_workspace_publication.py::test_a_pointer_only_root_bump_pushes_nothing_the_final_review_did_not_approve, tests/api/test_gates_pin.py::test_the_refresh_after_approving_the_final_gate_keeps_the_approved_head, tests/executor/test_gates_autoreview.py::test_an_agents_approval_of_the_final_gate_pins_the_head[unmoved], tests/executor/test_gates_autoreview.py::test_an_agents_approval_of_the_final_gate_pins_the_head[the-reviewer-commits], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[approved-over-an-agent-that-committed], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[approved-over-an-agent-that-committed-nothing], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[approved-over-an-agent-that-recorded-no-head], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[approved-another-gate-over-an-agent-that-committed], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[skipped-over-an-agent-that-committed], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[skipped-over-an-agent-that-committed-nothing], tests/api/test_review.py::test_approve_is_refused_while_a_must_fix_is_open_even_a_draft, tests/skills/test_gate_review.py::test_dispatch_is_a_worker_with_no_resume, tests/test_review_reply.py::test_the_reply_agent_runs_under_the_gate_told_to_change_nothing[the-final-gate], tests/test_escalate.py::test_a_turn_on_a_merge_node_records_its_tips_and_is_told_a_commit_goes_back[the-final-gate], tests/test_reviewed_head.py::test_only_a_rewrite_of_the_approved_head_moves_the_pin[the-approved-head-rebased], tests/test_reviewed_head.py::test_only_a_rewrite_of_the_approved_head_moves_the_pin[only-the-approved-checkout-moves], tests/test_reviewed_head.py::test_only_a_rewrite_of_the_approved_head_moves_the_pin[a-member-rebased], tests/test_reviewed_head.py::test_only_a_rewrite_of_the_approved_head_moves_the_pin[an-unreviewed-head-rebased], tests/test_reviewed_head.py::test_only_a_rewrite_of_the_approved_head_moves_the_pin[unreadable-after], tests/test_reviewed_head.py::test_only_a_rewrite_of_the_approved_head_moves_the_pin[nothing-pinned], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[approved-the-final-gate-with-the-shown-head], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[approved-the-final-gate-with-no-head], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[approved-the-final-gate-after-the-branch-moved], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[approved-another-gate], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[skipped-the-final-gate-with-the-shown-head], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[skipped-the-final-gate-with-no-head], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[skipped-the-final-gate-after-the-branch-moved], tests/api/test_gates_pin.py::test_passing_the_final_gate_pins_the_head_it_passes[skipped-another-gate], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[approved-with-no-head-stops-nothing], tests/api/test_gates_pin.py::test_passing_the_final_gate_over_a_live_agent_pins_nothing_it_wrote[skipped-with-no-head-stops-nothing], tests/test_reviewed_head.py::test_the_review_head_token_names_every_checkout[one-checkout], tests/test_reviewed_head.py::test_the_review_head_token_names_every_checkout[two-checkouts], tests/test_reviewed_head.py::test_the_review_head_token_names_every_checkout[two-checkouts-member-moved], tests/test_reviewed_head.py::test_the_review_head_token_names_every_checkout[a-tip-unreadable], tests/adapters/forge/test_run_reviewed_head.py::test_a_commit_that_reaches_the_forge_after_the_final_review_goes_back_for_review[the-forge-refuses-the-moved-head-so-it-is-brought-home-and-held], tests/adapters/forge/test_run_reviewed_head.py::test_a_commit_that_reaches_the_forge_after_the_final_review_goes_back_for_review[a-forge-commit-before-the-push-holds-instead-of-failing], tests/adapters/forge/test_run_reviewed_head.py::test_a_commit_that_reaches_the_forge_after_the_final_review_goes_back_for_review[a-force-pushed-forge-head-is-held-by-hand], tests/adapters/forge/test_run_reviewed_head.py::test_a_commit_that_reaches_the_forge_after_the_final_review_goes_back_for_review[head-off-the-branch-is-not-fast-forwarded], tests/adapters/forge/test_run_reviewed_head.py::test_a_commit_that_reaches_the_forge_after_the_final_review_goes_back_for_review[an-in-place-item-is-held-by-hand], tests/adapters/forge/test_run_reviewed_head.py::test_a_head_that_moves_on_the_forge_after_the_merge_was_asked_is_caught[an-open-merge-whose-forge-head-moved-is-cancelled-and-held], tests/adapters/forge/test_run_reviewed_head.py::test_a_head_that_moves_on_the_forge_after_the_merge_was_asked_is_caught[a-merge-that-landed-a-moved-head-stops-and-a-retry-stops-again], tests/adapters/forge/test_run_reviewed_head.py::test_a_head_that_moves_on_the_forge_after_the_merge_was_asked_is_caught[a-merged-mr-with-no-head-reported-is-done], tests/adapters/forge/test_run_reviewed_head.py::test_a_head_that_moves_on_the_forge_after_the_merge_was_asked_is_caught[a-merge-kraft-never-asked-for-is-not-checked], tests/adapters/forge/test_run_reviewed_head.py::test_a_merge_that_landed_an_unreviewed_head_stops_the_walk_for_a_person, tests/adapters/forge/test_gh_queue.py::test_merge_sends_what_gh_pr_merge_sends[by-branch], tests/adapters/forge/test_glab_mr.py::test_glab_merge_names_the_branch_when_no_number_is_known, tests/adapters/forge/test_gh_queue.py::test_a_merge_github_refuses_for_a_moved_head_raises_head_moved[stale-head], tests/adapters/forge/test_glab_mr.py::test_glab_merge_409_is_a_head_that_moved_and_names_the_forges[409-is-a-head-that-moved]
origin: src/kraft/reviewed_head.py -- each guard that held a merge node after one route (a repair, an escalation, a read_only handler) left another open; one check at the merge closes every route that moves the branch after the approval.

## REQ a-merge-nodes-read-only-on-failure-retries-the-merge-in-place

WHEN a merge node's merge fails for another reason than a drop and its
`read_only` `on_failure` finishes, the system SHALL ask the forge to merge
again in place; and IF that handler changed the worktree all the same, THEN
the system SHALL stop the item for a person with the span's approved gates
reopened and the item held at `restart_from`.
enforced-by: tests/executor/test_merge_rejection.py::test_a_read_only_on_failure_on_a_merge_node_retries_the_merge_in_place[merges-in-place], tests/executor/test_merge_rejection.py::test_a_read_only_on_failure_on_a_merge_node_retries_the_merge_in_place[a-commit-is-caught-and-held]
origin: src/kraft/executor/walk.py §_sentinel_stop -- the straggler sweep commits a read_only scope's write onto the branch the merge pushes, so the stop alone would leave it one retry away from the forge.

## REQ a-restart-mid-rejection-never-merges-the-repair-unseen

IF Kraft restarts while a merge rejection is unanswered -- the repair running,
or the rewind's writes cut short -- THEN the resume SHALL stop the item for a
person rather than walk or stop it at the merge node, and WHEN a repair
started after the drop, or the dropped checkout's branch is no longer at the
head the drop recorded, or cannot be read, it SHALL first reopen the approved
gates and hold the item at `restart_from`. A drop the walk already answered
SHALL NOT hold the item again. The hold SHALL be
written before any stop, and a rewind SHALL stand the item at `restart_from`
before the walk enters it, so that no crash leaves the repair's commit one
retry away from the forge.
enforced-by: tests/executor/test_merge_rejection_resume.py::test_a_daemon_restart_mid_rejection_never_merges_the_repair_unseen[during-the-repair-after-it-committed], tests/executor/test_merge_rejection_resume.py::test_a_daemon_restart_mid_rejection_never_merges_the_repair_unseen[during-the-repair-before-any-commit], tests/executor/test_merge_rejection_resume.py::test_a_daemon_restart_mid_rejection_never_merges_the_repair_unseen[restarting-after-the-gates-reopened], tests/executor/test_merge_rejection_resume.py::test_a_daemon_restart_mid_rejection_never_merges_the_repair_unseen[before-a-rebased-conflict-s-rewind], tests/executor/test_merge_rejection_resume.py::test_the_cursor_leaves_merge_before_the_walk_stops_or_moves_on[the-repair-s-stop], tests/executor/test_merge_rejection_resume.py::test_the_cursor_leaves_merge_before_the_walk_stops_or_moves_on[the-cap-stop], tests/executor/test_merge_rejection_resume.py::test_the_cursor_leaves_merge_before_the_walk_stops_or_moves_on[the-restart], tests/executor/test_merge_rejection_resume.py::test_a_restart_back_on_merge_does_not_answer_the_old_drop_again
origin: src/kraft/executor/walk.py §hold_interrupted_repair -- a retry's default target is the node the item stands on: left on `merge`, a retry pushes and merges code no gate saw.

## REQ a-repair-that-commits-nothing-stops-for-a-person

IF the merge-rejection repair commits nothing, or fails, THEN the system SHALL
stop the item for a person and SHALL NOT rewind, since a head the train already
rejected would only be rejected again. A commit it made on the item's branch in
any checkout other than the dropped one -- the root, or a workspace member
still to merge -- SHALL hold the item at `restart_from` with the gates reopened.
enforced-by: tests/executor/test_merge_rejection.py::test_a_repair_that_commits_nothing_stops_for_a_human[code], tests/executor/test_merge_rejection.py::test_a_repair_that_commits_nothing_stops_for_a_human[unrebased-conflict], tests/executor/test_merge_rejection.py::test_a_repair_that_commits_nothing_stops_for_a_human[no-drop-recorded], tests/executor/test_merge_rejection.py::test_a_repair_that_commits_nothing_stops_for_a_human[a-members-drop], tests/executor/test_merge_rejection.py::test_a_repair_that_commits_nothing_stops_for_a_human[another-member]
origin: src/kraft/executor/walk.py §_repair_merge_rejection

## REQ returning-to-a-dropped-merge-repairs-before-it-merges

WHEN the walk comes back to a merge node whose drop nothing has answered since
-- a rate-limit relaunch, a resume after a pause, or a person's retry of that
node after the repair stopped -- the system SHALL run the node's
`on_merge_rejected` repair again, with the person's steer, or finish the
rewind, and SHALL NOT ask the forge to merge the head it rejected. Only
entering the chain's first `chain_finalized` gate (the last gate before the
merge node, when the chain marks none), or a node before that gate, as a retry
from there does, answers the drop, and the walk then queues the reviewed head;
entering the merge node itself, or a node between that gate and it -- a later
gate an agent answers included -- SHALL NOT.
enforced-by: tests/executor/test_merge_rejection_resume.py::test_back_on_merge_after_an_unfinished_repair_the_repair_runs_again[rate-limited], tests/executor/test_merge_rejection_resume.py::test_back_on_merge_after_an_unfinished_repair_the_repair_runs_again[paused], tests/executor/test_merge_rejection_resume.py::test_back_on_merge_after_an_unfinished_repair_the_repair_runs_again[retry-after-nothing-committed], tests/executor/test_merge_rejection_resume.py::test_back_on_merge_after_an_unfinished_repair_the_repair_runs_again[retry-after-a-question], tests/executor/test_merge_rejection_resume.py::test_a_retry_back_through_the_gate_answers_the_drop[from-the-gate], tests/executor/test_merge_rejection_resume.py::test_a_retry_back_through_the_gate_answers_the_drop[from-an-earlier-node], tests/executor/test_merge_rejection_resume.py::test_a_retry_back_through_the_gate_answers_the_drop[from-the-final-gate], tests/executor/test_merge_rejection_resume.py::test_back_on_merge_after_an_unfinished_repair_the_repair_runs_again[retry-after-a-failed-start], tests/executor/test_merge_rejection_resume.py::test_a_retry_past_the_gate_does_not_answer_the_drop[after-the-last-gate], tests/executor/test_merge_rejection_resume.py::test_a_retry_past_the_gate_does_not_answer_the_drop[behind-a-later-gate], tests/executor/test_merge_rejection.py::test_a_stop_after_the_repair_committed_holds_the_item_at_restart_from[paused-after-commit]
origin: src/kraft/executor/walk.py §walk_node -- the rate-limit poller and the resume door walk from the cursor without reconciling the node, and a retry's default target is the node the item stands on.

## REQ merge-rejection-rewinds-are-bounded

The system SHALL count a node's merge-rejection rewinds under
`<node>.on_merge_rejected`, with 3 attempts over 7 days unless `policy.yaml`'s
`loops:` names that key, and SHALL NOT take the policy's `default:`. WHEN a
rewind would pass the cap, the system SHALL stop the item with the stop kind
`cap` before running the repair agent. A person's retry SHALL give the count
back.
enforced-by: tests/executor/test_merge_rejection.py::test_merge_rejection_rewinds_are_capped[no-agent], tests/executor/test_merge_rejection.py::test_merge_rejection_rewinds_are_capped[cap-after-repair], tests/executor/test_merge_rejection.py::test_merge_rejection_rewinds_never_take_the_policy_default, tests/store/test_counters.py::test_a_persons_retry_gives_every_restart_counter_back
origin: src/kraft/executor/walk.py §MERGE_REJECTED_CAP -- the span never clears this counter; that is what stops a train that rejects every pass from looping forever, and the policy default's one-hour clock would run out while `final_review` waits for a person.

## REQ a-merge-taken-off-by-hand-is-not-requeued

IF a merge request is taken off the merge train or queue by a person, or for a
reason Kraft cannot read -- whatever a merge group's run says when the forge's
reason names a person or another cause -- THEN the system SHALL stop the item
for a person and SHALL NOT re-queue it, rebase it, or run a repair or any
recovery for it, even where the merge node declares `on_merge_rejected`; and
the stop SHALL NOT be one automatic escalation answers.
enforced-by: tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[removed-by-person], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[cancelled-by-person], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[dropped-by-person], tests/executor/test_merge_rejection.py::test_a_drop_nothing_may_repair_stops_promptly_for_a_person[taken-off-by-hand], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[removed-by-hand-whatever-the-run-says], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[removed-by-hand-even-naming-failed-checks], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[another-reason-whatever-the-run-says], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[removal-with-no-reason], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[removal-with-no-reason-after-a-cancelled-rebuild], tests/adapters/forge/test_gh_queue.py::test_merge_queue_reads_the_queue[removed-by-hand-in-enum-words], tests/adapters/forge/test_glab_train.py::test_merge_queue_reads_the_train[a-person-cancelled-the-add]
origin: src/kraft/adapters/forge/run.py §_merge_dropped -- Kraft never fights a person who took the merge request off the train.

## REQ train-infra-failure-requeues-the-same-head

WHEN the merge train or queue drops a merge request because its own runners
failed, the system SHALL ask the forge to queue the same head again, with no
agent, no rebase and no rewind, up to the `ci_infra:<node>` budget of 2
re-queues, and SHALL then stop the item for a person.
enforced-by: tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[infra-requeues], tests/adapters/forge/test_run_merge_queue.py::test_merge_handles_a_dropped_queue[infra-cap-spent]
origin: src/kraft/adapters/forge/run.py §_merge_dropped -- asking again after a drop does not break "ask at most once per head" (Kraft-l98h6): that rule guards against asking while the forge still holds the request.

## REQ a-merge-drop-without-the-policy-stops-promptly

IF the merge train or queue drops a merge request and the merge node declares
no `on_merge_rejected`, THEN the system SHALL stop the item for a person at
once, without waiting out the merge timeout, running a repair, a task's or the
node's `on_failure` or a fix loop, or rewinding; and the stop SHALL NOT be one
automatic escalation answers, whose retry could re-queue it or merge its own
commit unseen -- the drop on the re-measure after the node's `on_failure`
included.
enforced-by: tests/executor/test_merge_rejection.py::test_a_drop_nothing_may_repair_stops_promptly_for_a_person[no-policy], tests/executor/test_merge_rejection.py::test_a_drop_nothing_may_repair_stops_promptly_for_a_person[on-failure-is-no-drop-s-repair], tests/executor/test_merge_rejection.py::test_a_drop_on_a_re_measure_stops_promptly_for_a_person[after-on-failure], tests/executor/test_merge_rejection.py::test_a_drop_on_a_re_measure_stops_promptly_for_a_person[after-on-failure-in-a-fix-loop]
origin: src/kraft/executor/dispatch.py §measure_node

## REQ group-is-made-only-by-chain-revision

The system SHALL refuse a `group` node in a chain file, and SHALL accept one only
when it reads a stored snapshot or applies a chain revision; a group's body SHALL
hold no forge task, no `on_merge_rejected` and no `on_base_changed`.
enforced-by: tests/templates/test_groups.py::test_a_chain_file_cannot_declare_a_group, tests/templates/test_groups.py::test_a_stored_chain_may_hold_a_group, tests/templates/test_groups.py::test_a_group_body_refuses[forge-task], tests/templates/test_groups.py::test_a_group_body_refuses[on-merge-rejected], tests/templates/test_groups.py::test_a_group_body_refuses[on-base-changed]
origin: src/kraft/templates/models.py §GroupNode

## REQ reads-do-not-cross-a-group

IF a task's `reads` entry names a task on the other side of a group's boundary,
THEN the system SHALL refuse the chain, and SHALL accept a `reads` entry between
two nodes of one group's body.
enforced-by: tests/templates/test_groups.py::test_reads_may_not_cross_a_group_boundary[into-the-body], tests/templates/test_groups.py::test_reads_may_not_cross_a_group_boundary[out-of-the-body], tests/templates/test_groups.py::test_reads_between_body_nodes_are_accepted
origin: src/kraft/templates/models.py §_reads_name_earlier_writers

## REQ chain-revision-slices-a-plan-that-declares-slices

WHEN the approved plan has a valid `## Slices` section and the item is neither a
workspace item nor an in-place item, the system SHALL add a `slice` entry to the
chain revision's change set itself, wrapping the implementing node and the
execution nodes right after it in a group, so that the revision gate asks a person;
a `slice` entry in the agent's own change set SHALL be refused, and a plan with no
usable section SHALL leave the change set as the agent wrote it.
enforced-by: tests/templates/test_slicing.py::test_the_body_stops_before_a_node_a_gate_shows, tests/templates/test_slicing.py::test_the_default_chain_slices_implementation_and_verification, tests/templates/test_slicing.py::test_it_does_not_slice_and_says_why[no-section], tests/templates/test_slicing.py::test_an_agent_cannot_declare_a_slice[slice], tests/templates/test_slicing.py::test_an_agent_cannot_declare_a_slice[unslice], tests/executor/test_chain_revision.py::test_a_plan_with_slices_makes_the_revision_gate_ask, tests/executor/test_chain_revision.py::test_a_plan_without_slices_still_advances_without_a_human, tests/api/test_chain_revision_gate.py::test_an_agent_reviewed_sliced_revision_applies_without_a_stale_error
origin: src/kraft/templates/slicing.py

## REQ the-join-never-trusts-a-child

IF a completed child's range holds a commit that already names a `cherry picked
from` line, a merge commit, a head that does not descend from the fork commit or
from its docs commit, a moved `.lfsconfig`, or a branch that has moved since it
completed, THEN the system
SHALL stop the parent for a person, naming the child, before it replays any
of that child's commits.
enforced-by: tests/executor/test_join.py::test_a_child_commit_with_a_forged_cherry_pick_line_is_refused, tests/executor/test_join.py::test_a_child_head_not_descending_from_the_fork_is_refused, tests/executor/test_join.py::test_a_merge_commit_in_a_child_is_refused, tests/executor/test_join.py::test_a_child_branch_moved_after_completion_is_refused, tests/executor/test_join.py::test_a_moved_lfsconfig_in_a_child_stops_the_join, tests/executor/test_join.py::test_a_child_branch_reset_past_its_docs_commit_is_refused
origin: src/kraft/executor/join.py

## REQ the-join-resumes-without-losing-resolved-work

WHEN the join resumes at a slice whose pick was running, the system SHALL put the
parent back at the commit before that slice without trusting the worktree's git
folder, and WHEN it resumes at a slice handed off to a person, the system SHALL
NOT reset the branch and SHALL go on only when no git operation is in progress,
HEAD is on the parent's branch, the tree is clean and every commit of the slice is
there.
enforced-by: tests/executor/test_join.py::test_a_crash_while_picking_puts_the_parent_back_and_picks_again, tests/executor/test_join.py::test_put_back_does_not_follow_a_planted_sequencer_symlink, tests/executor/test_join.py::test_a_conflict_hands_off_and_never_resets_on_retry, tests/executor/test_join.py::test_a_handed_off_slice_that_is_still_missing_stops_again, tests/executor/test_join.py::test_a_handed_off_slice_resolved_but_unsettled_stops_without_a_reset[dirty-tree], tests/executor/test_join.py::test_a_handed_off_slice_resolved_but_unsettled_stops_without_a_reset[operation-in-progress], tests/executor/test_join.py::test_a_handed_off_slice_resolved_but_unsettled_stops_without_a_reset[head-off-the-branch]
origin: src/kraft/executor/join.py

## REQ a-child-completed-before-it-started-joins-as-nothing

WHEN a person completed a child before it had a worktree, so that it has no docs
commit and no pinned head, the join SHALL record that slice joined with nothing
replayed and say so in what the slice skipped, rather than stop on it.
enforced-by: tests/executor/test_join.py::test_a_child_completed_by_hand_before_it_started_has_nothing_to_replay
origin: src/kraft/executor/join.py

## REQ a-childs-docs-commit-is-recorded-once

WHEN a child's worktree is made again over its branch, the system SHALL keep the
docs commit it recorded the first time.
enforced-by: tests/test_builtins_children.py::test_a_child_worktree_made_again_keeps_its_first_docs_commit
origin: src/kraft/builtins.py

## REQ a-group-has-no-caps-and-its-conflict-handler-writes

The system SHALL refuse a `policy` on a `group` node and a `read_only` or
runner-placed `on_conflict` on one, and SHALL leave `group` out of the chain-file
schemas an editor checks: a slice carries the caps it inherited, and the join's
conflict handler writes by design, placed where the group is.
enforced-by: tests/templates/test_groups.py::test_a_group_body_refuses[group-caps], tests/templates/test_groups.py::test_a_group_body_refuses[read-only-join-conflict-handler], tests/templates/test_groups.py::test_a_group_body_refuses[runner-placed-join-conflict-handler], tests/templates/test_groups.py::test_a_stored_chain_may_hold_a_group, tests/test_config_schemas.py::test_the_chain_schema_takes_an_extending_chain[group]
origin: src/kraft/templates/models.py §GroupNode

## REQ chain-revision-gives-the-group-the-librarys-join-conflict-handler

WHEN chain revision wraps a slice group and the library has a task
`resolve_join_conflict`, its own or else the built-in add-on's, the system SHALL
make that task the group's `on_conflict`, at `<group>.on_conflict`; with no such
task the group SHALL have none.
enforced-by: tests/templates/test_slicing.py::test_the_group_takes_the_librarys_join_conflict_handler[none-in-the-library], tests/templates/test_slicing.py::test_the_group_takes_the_librarys_join_conflict_handler[its-own], tests/templates/test_slicing.py::test_the_group_takes_the_librarys_join_conflict_handler[the-built-in-add-ons], tests/templates/test_slicing.py::test_the_group_takes_the_librarys_join_conflict_handler[its-own-before-the-built-in]
origin: src/kraft/templates/slicing.py §join_conflict_handler

## REQ a-join-conflict-goes-to-the-groups-handler-before-a-person

WHEN a slice conflicts at the join and the group has an `on_conflict` handler, the
system SHALL first put the parent back at the last joined commit and hand the slice
off, then run the handler as a recovery handler in the parent's worktree with a
note naming the slice, its range, the conflicting files and the steps a person
would be given; it SHALL record the slice joined and go on only when the handler
answered `ok` and the applied-check finds every commit of the slice on a settled
worktree, and otherwise SHALL put the parent back at that commit again and stop for
a person with the same steps; a handler stopped by a pause, a rate limit or a cap
SHALL leave the parent put back at that commit too; and IF the handler left the
parent where it cannot be put back, THEN the stop SHALL name that commit to reset
to. With no handler a join conflict SHALL stop for a
person.
enforced-by: tests/executor/test_join.py::test_the_conflict_handler_resolves_and_the_join_goes_on, tests/executor/test_join.py::test_a_conflict_the_handler_does_not_join_stops_for_a_person[it-fails], tests/executor/test_join.py::test_a_conflict_the_handler_does_not_join_stops_for_a_person[it-fails-having-picked-it-all], tests/executor/test_join.py::test_a_conflict_the_handler_does_not_join_stops_for_a_person[it-says-ok-having-done-nothing], tests/executor/test_join.py::test_a_conflict_the_handler_does_not_join_stops_for_a_person[it-says-ok-mid-pick], tests/executor/test_join.py::test_a_handler_cut_short_gets_a_fresh_turn_on_resume[a-stop-it-answers], tests/executor/test_join.py::test_a_handler_that_leaves_another_operation_names_where_to_reset[at-its-verdict], tests/executor/test_join.py::test_a_conflict_hands_off_and_never_resets_on_retry
origin: src/kraft/executor/join.py §_conflict -- the applied-check is bookkeeping, not a security boundary: verification and the human gates after the join judge the code, and the handler gets nothing an `on_failure` handler lacks (`dispatch.run_recovery`).

## REQ the-join-clears-what-its-conflict-handler-left-untracked

WHEN the group's conflict handler ends, the system SHALL NOT sweep what it left
uncommitted into a commit, while every other agent task, recovery handler and
rebase conflict handler keeps that sweep; WHEN the handler answered `ok`, the join
SHALL first remove from the parent's worktree what git neither tracks nor ignores,
keeping ignored files, nested repositories, Kraft's own notes and what the setup
installed, and SHALL name the removed paths in a `join_leftovers_removed` event, in
the slice's join notes and in any stop; tracked changes the handler left SHALL NOT
be discarded and SHALL keep the slice not joined.
enforced-by: tests/executor/test_join.py::test_a_handler_that_resolves_but_leaves_files_untracked_joins[untracked], tests/executor/test_join.py::test_a_handler_that_resolves_but_leaves_files_untracked_joins[ignored-stays], tests/executor/test_join.py::test_a_conflict_the_handler_does_not_join_stops_for_a_person[it-says-ok-leaving-a-tracked-edit], tests/executor/test_join.py::test_every_agent_task_is_swept_but_the_joins_conflict_handler[a-task], tests/executor/test_join.py::test_every_agent_task_is_swept_but_the_joins_conflict_handler[a-recovery], tests/executor/test_join.py::test_every_agent_task_is_swept_but_the_joins_conflict_handler[a-rebase-conflict], tests/executor/test_join.py::test_every_agent_task_is_swept_but_the_joins_conflict_handler[the-joins]
origin: src/kraft/executor/join.py §_clear_leftovers -- a sweep commit carries no `cherry picked from` line, so the applied-check would throw away a correct resolution over a stray `.orig`; an uncommitted tracked edit may be part of the resolution, so a person decides.

## REQ a-conflict-handler-cut-short-gets-a-fresh-turn

WHEN a pause, a stop or a restart ends the group's conflict handler before it gives
a verdict, the system SHALL keep the slice as the handler's, not a person's; WHEN
the join then resumes, it SHALL remove what the handler left untracked and not
ignored, SHALL join the slice without running the handler again if the
applied-check finds it whole, and otherwise SHALL put the parent back where the
join stopped and pick the slice again, so the handler gets a fresh turn in a new
session, never one from before; a parent it cannot put back SHALL stop for a
person naming the commit to reset to. Each resume SHALL be recorded in a
`join_handler_resumed` event naming its outcome. Once the handler has given a
verdict, the slice SHALL be a person's. The handler SHALL get one such fresh turn
per child: WHEN it is cut short again and the slice is not whole, the join SHALL
put the parent back, make the slice a person's and stop for a person with the
steps; another child's fresh turn SHALL not count against it.
enforced-by: tests/executor/test_join.py::test_a_handler_cut_short_gets_a_fresh_turn_on_resume[a-pause-cancels-the-walk], tests/executor/test_join.py::test_a_handler_cut_short_gets_a_fresh_turn_on_resume[a-stop-it-answers], tests/executor/test_join.py::test_a_restart_mid_handler_reruns_it_unless_its_work_is_whole[mid-pick], tests/executor/test_join.py::test_a_restart_mid_handler_reruns_it_unless_its_work_is_whole[after-it-finished], tests/executor/test_join.py::test_a_restart_mid_handler_reruns_it_unless_its_work_is_whole[whole-beats-the-cap], tests/executor/test_join.py::test_a_restart_mid_handler_reruns_it_unless_its_work_is_whole[another-childs-rerun], tests/executor/test_join.py::test_a_restart_mid_handler_reruns_it_unless_its_work_is_whole[cut-short-twice-hands-off], tests/executor/test_join.py::test_a_handler_that_leaves_another_operation_names_where_to_reset[on-its-resume], tests/executor/test_join.py::test_a_conflict_the_handler_does_not_join_stops_for_a_person[it-fails], tests/store/test_sessions_reuse.py::test_reusable_session_excludes_a_session_from_before_a_restart[join_handler_resumed]
origin: src/kraft/executor/join.py §_replay_one -- a pause cancels the walk mid-handler, as a crash kills it, so the handler's turn was lost and the slice stopped for a person; the fresh turn runs at the same commit and round, so its earlier session is kept from standing in for it (`store.reusable_session`).

## REQ chain-revision-again-slices-the-plan-as-it-then-stands

WHEN chain revision runs again over a chain that already holds a slice group, after
a rewind to the plan or earlier, the system SHALL take the group out first and
rebuild it from the plan as it then stands, or leave it out saying why, and SHALL
reset the group's state to deciding with its generation kept, so that the next
entry slices the next generation.
enforced-by: tests/templates/test_slicing.py::test_revision_again_takes_the_group_out_and_decides_afresh[rebuilt], tests/templates/test_slicing.py::test_revision_again_takes_the_group_out_and_decides_afresh[left-out], tests/executor/test_chain_revision.py::test_approving_a_sliced_revision_gives_the_run_chain_a_group[rebuilt], tests/executor/test_chain_revision.py::test_approving_a_sliced_revision_gives_the_run_chain_a_group[left-out]
origin: src/kraft/templates/slicing.py

## REQ a-rewind-to-the-plan-is-the-way-on-from-dropped-slices

IF a parent's slices are unjoined, THEN the system SHALL refuse a retry from an
earlier node, `skip`, `complete`, and a draft acting at or behind the group; and IF
every slice was dropped, THEN it SHALL refuse a retry alone and take a retry that
rewinds to the plan or earlier, `retry --restart` included. Once it has rewound, the
parent is being re-planned: while its cursor stands behind the group, nothing is
unjoined and every door but the group's is open.
enforced-by: tests/api/test_lifecycle_slices.py::test_a_parent_being_replanned_has_every_door_but_the_groups[retry-alone], tests/api/test_lifecycle_slices.py::test_a_parent_being_replanned_has_every_door_but_the_groups[restart-at-the-first-node], tests/api/test_lifecycle_slices.py::test_a_parent_being_replanned_has_every_door_but_the_groups[skip], tests/api/test_lifecycle_slices.py::test_an_unjoined_parent_refuses_a_retry_from_an_earlier_node[path-plan], tests/api/test_lifecycle_slices.py::test_an_unjoined_parent_refuses_a_retry_from_an_earlier_node[restart], tests/api/test_lifecycle_slices.py::test_a_retry_with_every_slice_dropped_wants_a_rewind[retry-alone], tests/api/test_lifecycle_slices.py::test_a_retry_with_every_slice_dropped_wants_a_rewind[at-the-group], tests/api/test_lifecycle_slices.py::test_a_retry_with_every_slice_dropped_wants_a_rewind[rewind-to-the-plan], tests/api/test_lifecycle_slices.py::test_a_retry_with_every_slice_dropped_wants_a_rewind[restart], tests/api/test_lifecycle_slices.py::test_a_draft_may_not_move_an_unjoined_parent_back[at-the-group], tests/api/test_lifecycle_slices.py::test_a_draft_may_not_move_an_unjoined_parent_back[after-the-group]
origin: src/kraft/api/routes/lifecycle.py §_retry

## REQ the-parents-cap-is-the-familys

WHEN a parent's spend cap is set or raised, the system SHALL write the new cap to each of
its unended slices and retry the slices the family cap stopped, and SHALL leave a
slice stopped for any other reason as it was; a pause of the family, a parent's
cap firing or the family check SHALL end the walk task of each slice it pauses.
enforced-by: tests/api/test_lifecycle_slices.py::test_raising_the_parents_cap_reaches_and_retries_the_slices_it_stopped[the-policy-cap], tests/api/test_lifecycle_slices.py::test_raising_the_parents_cap_reaches_and_retries_the_slices_it_stopped[the-items-own-cap], tests/api/test_lifecycle_slices.py::test_a_cap_set_on_the_parent_is_the_cap_its_slices_check[the-items-own-cap], tests/api/test_lifecycle_slices.py::test_a_cap_set_on_the_parent_is_the_cap_its_slices_check[the-policy-cap], tests/api/test_lifecycle_slices.py::test_pause_and_resume_cascade_to_the_children_the_parent_paused, tests/executor/test_budget_caps.py::test_the_family_check_stops_a_waiting_parent_and_pauses_its_children
origin: src/kraft/executor/slices.py §resume_family

## REQ a-parents-refusal-wakes-no-slice

IF a parent's resume or retry is refused, THEN the system SHALL leave its slices
asleep, and SHALL queue on re-entry only the slices the fork filed paused and never
queued, and only once the parent's own claim has held.
enforced-by: tests/api/test_lifecycle_slices.py::test_a_parent_that_only_queues_leaves_the_slices_asleep[resume-paused], tests/api/test_lifecycle_slices.py::test_a_parent_that_only_queues_leaves_the_slices_asleep[retry-needs_human], tests/api/test_lifecycle_slices.py::test_a_parent_refusal_leaves_the_slices_asleep[resume-paused], tests/api/test_lifecycle_slices.py::test_a_parent_refusal_leaves_the_slices_asleep[retry-needs_human], tests/executor/test_slices.py::test_re_entry_queues_only_the_children_the_fork_filed_paused[never-queued], tests/executor/test_slices.py::test_re_entry_queues_only_the_children_the_fork_filed_paused[paused-by-a-person-after-it-queued], tests/executor/test_slices.py::test_a_prelude_stopped_in_its_second_node_resumes_there
origin: src/kraft/api/routes/lifecycle.py §resume_work_item

## REQ a-slice-archives-and-inherits-with-its-parent

WHEN a parent is archived, by a person or by the poller, or its slices' parent is
already archived, the system SHALL archive the slices of every generation with it;
and a slice SHALL be filed with the parent's harness overrides, cross-repo paths
and merge policy.
enforced-by: tests/test_archive_poller.py::test_a_slices_child_is_archived_only_after_its_parent_joined[with-an-archived-parent], tests/api/test_lifecycle_slices.py::test_archiving_a_parent_already_archived_alone_archives_its_slices_too, tests/store/test_slices.py::test_children_are_filed_together_or_not_at_all, tests/executor/test_slices.py::test_a_group_with_two_slices_files_two_children_and_waits
origin: src/kraft/archive.py
