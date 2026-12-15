"""Every heading of DESIGN §6 and §6½ maps to a test that executes it
(enricai/leerie#1199): leerie is about to be optimised, and no optimisation
may land until a regression in any guarded behaviour turns a test red.

`SECTION6_TESTS` is the map: each `### ` heading of §6 (*Worktree and
integration model*) and §6½ (*Per-repo dependency provisioning*), verbatim,
to the tests that execute that behaviour and assert its outcome. The guard
holds it to the document in both directions — a heading with no entry fails,
and so does an entry whose heading is gone — and to the suite: every named
test exists, and none is only a read of leerie's source (`inspect.getsource`,
`ast.parse` of the orchestrator), which passes whatever the code does.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN = REPO_ROOT / "docs" / "DESIGN.md"

SECTION6_TESTS: dict[str, list[str]] = {
    "Isolation": [
        "tests/test_tree_repos.py::test_each_committing_tree_has_its_own_repository",
        "tests/test_run_repo.py::test_a_worker_cannot_move_the_users_branches"],
    "A process's writes reach another only through a commit or a declared channel": [
        "tests/test_landlock_isolation.py::test_r20_h1_held_out_content_does_not_reach_a_later_worker",
        "tests/test_worker_config_isolation.py::test_a_hook_one_worker_plants_never_runs_in_another"],
    "Each worker's own configuration and temporary directories": [
        "tests/test_worker_config_isolation.py::test_a_hook_one_worker_plants_never_runs_in_another",
        "tests/test_worker_config_isolation.py::test_each_worker_has_its_own_tmpdir_removed_after_the_call"],
    "The run's own repository (RC4, I4)": [
        "tests/test_run_repo.py::test_run_repo_is_bare_self_contained_and_holds_only_the_base",
        "tests/test_run_repo.py::test_a_workers_stash_pop_never_sees_the_users_stash"],
    "A worker writes only where it is granted (I5)": [
        "tests/test_extra_reads.py::test_a_confined_child_reads_a_view_and_cannot_write_it",
        "tests/test_tree_repos.py::test_a_confined_worker_commits_but_cannot_move_another_branch"],
    'A grant scan that cannot read is never "nothing there"': [
        "tests/test_grant_scan_never_empty.py::test_an_unlistable_directory_is_an_error_not_an_empty_one",
        "tests/test_grant_scan_never_empty.py::test_a_confined_scan_without_a_record_raises_naming_the_directory"],
    "The orchestrator's root is leerie's; a repository's root is only a confined process's": [
        "tests/test_worker_root_view.py::test_confined_argv_names_the_worker_root_only_where_it_is_used",
        "tests/test_worker_root_view.py::test_a_run_started_on_a_repository_image_needs_its_worker_root",
        "tests/test_confinement_entry_refusals.py::test_a_worker_view_probe_that_cannot_run_stops_the_run"],
    "Leerie names its own Python by path": [
        "tests/test_leerie_python_is_named.py::test_the_repo_lock_runs_the_image_interpreter_beside_a_repositorys_pin",
        "tests/test_repo_lock_is_portable.py::test_the_lock_needs_no_flock_binary"],
    "A worker's commands cannot reach its CLI": [
        "tests/test_worker_commands_cannot_reach_the_cli.py::test_code_the_worker_runs_cannot_write_into_its_transcript",
        "tests/test_worker_commands_cannot_reach_the_cli.py::test_a_settings_prefix_below_leeries_cannot_unset_it"],
    "The CLI's own git runs on leerie's terms": [
        "tests/test_clis_own_git_is_leeries.py::test_next_workers_cli_runs_nothing_the_last_worker_planted",
        "tests/test_clis_own_git_is_leeries.py::test_the_shim_fails_closed"],
    "Leerie's runs of the repository's commands are confined too (I5, measurements)": [
        "tests/test_measurement_confinement.py::test_a_measured_command_works_in_its_own_tree",
        "tests/test_measurement_confinement.py::test_a_measured_command_is_refused_the_runs_state"],
    "A repository command gets nothing the operator handed leerie for itself": [
        "tests/test_repo_command_gets_no_operator_credentials.py::test_a_repository_command_starts_with_none_of_them"],
    "Leerie's git never takes a tree's repository from the tree": [
        "tests/test_tree_git_is_addressed.py::test_every_read_of_a_tampered_tree_reads_the_real_repository",
        "tests/test_ref_less_clone_git_is_leeries.py::test_leeries_reads_of_the_clone_run_nothing_it_planted"],
    "Leerie never writes through a path confined code shaped": [
        "tests/test_beneath_refusals.py::test_write_beneath_never_writes_outside_the_anchor",
        "tests/test_beneath_refusals.py::test_remove_beneath_never_removes_outside_the_anchor",
        "tests/test_store_classes.py::test_an_adopted_install_is_never_moved_through_a_link"],
    "Leerie never reads through a link a repository holds": [
        "tests/test_leerie_reads_never_follow_links.py::test_read_text_beneath_refuses_a_link_at_the_file_and_on_the_way",
        "tests/test_resolve_repo_image_tag.py::test_a_linked_dockerfile_is_never_read_nor_reused"],
    "No host path comes from a repository": [
        "tests/test_repo_config_names_no_location.py::test_a_location_key_in_leerie_toml_stops_the_launcher"],
    "A repository chooses no operator authority": [
        "tests/test_repo_config_chooses_no_authority.py::test_an_authority_key_stops_a_fresh_run_before_anything_runs"],
    "A path is the file it names, not its spelling": [
        "tests/test_a_path_is_the_file_not_its_spelling.py::test_a_tracked_file_under_another_name_is_not_the_operators"],
    "A confined command's scratch is short and private": [
        "tests/test_measurement_tmp.py::test_a_measured_command_binds_a_socket_in_its_tmpdir",
        "tests/test_measurement_tmp.py::test_the_private_tmp_goes_with_its_tree"],
    "Every confined process has its own `/tmp`, `/dev/shm` and IPC, and sees every other mount read-only": [
        "tests/test_landlock_isolation.py::test_isolate_gives_each_command_its_own_tmp_and_keeps_its_grants",
        "tests/test_landlock_isolation.py::test_isolate_makes_metadata_outside_the_grants_read_only",
        "tests/test_landlock_isolation.py::test_isolate_root_is_the_callers_and_ipc_is_its_own",
        "tests/test_isolation_gate_wiring.py::test_with_no_container_an_isolation_test_is_skipped_naming_why"],
    "Every confined process has its own home": [
        "tests/test_confined_home.py::test_a_worker_names_its_home_and_the_layer",
        "tests/test_confinement_entry_refusals.py::test_a_probe_write_that_reached_the_real_home_stops_the_run",
        "tests/test_worker_sees_tree_install.py::test_a_falsifier_runs_the_pytest_leeries_pip_install_put_in_its_lane"],
    "The setup hook writes the run layer, never the host's toolchains": [
        "tests/test_run_layer.py::test_the_hook_writes_the_new_layer_and_names_no_host_directory",
        "tests/test_setup_hook_discovery.py::test_the_hook_writes_no_host_directory_and_not_the_run"],
    "A confined process has its own network; the outside is reached only through leerie's proxy": [
        "tests/test_confined_network.py::test_a_command_without_egress_has_loopback_and_nothing_else",
        "tests/test_leerie_services_refuse.py::test_the_egress_proxy_refuses_each_request_it_does_not_serve",
        "tests/test_leerie_services_refuse.py::test_a_forward_to_a_port_nothing_listens_on_is_closed"],
    "A held-out evaluation runs alone, in a world that dies with it (I3)": [
        "tests/test_landlock_isolation.py::test_files_in_dev_shm_and_tmp_die_with_the_sandbox",
        "tests/test_landlock_isolation.py::test_leftover_processes_end_with_the_sandbox",
        "tests/test_landlock_isolation.py::test_outer_processes_cannot_be_signalled",
        "tests/test_heldout_sandbox_preflight.py::test_a_held_out_run_is_always_sandboxed"],
    "No leerie service is reachable by a path from a process it does not serve (I3, I5)": [
        "tests/test_leerie_services_refuse.py::test_only_the_processes_a_service_serves_can_name_its_socket",
        "tests/test_leerie_services_refuse.py::test_the_claim_socket_answers_only_a_claim",
        "tests/test_cgroup_broker_descriptor.py::test_the_orchestrator_reaches_the_broker_through_its_descriptor_alone"],
    "No database server leerie starts is ever unconfined": [
        "tests/test_heldout_sandbox_callers.py::test_the_schema_push_runs_inside_the_commands_confinement",
        "tests/test_heldout_sandbox_callers.py::test_f1_the_commands_own_server_runs_nothing_outside_its_grant"],
    "A confined command's processes end with it": [
        "tests/test_measurement_tmp.py::test_a_background_process_is_gone_when_run_streaming_returns",
        "tests/test_measurement_tmp.py::test_a_timed_out_commands_processes_are_gone"],
    "A confinement failure stops the run; it is never a result": [
        "tests/test_confinement_refusal_stops_the_run.py::test_a_measurement_or_install_refused_stops_instead_of_failing",
        "tests/test_confinement_entry_refusals.py::test_a_sandbox_probe_that_cannot_run_stops_the_run",
        "tests/test_confinement_entry_refusals.py::test_every_property_of_a_good_report_is_required"],
    "A command leerie runs starts with the signal dispositions it would have outside leerie": [
        "tests/test_commands_keep_default_signals.py::test_the_shim_starts_its_command_with_default_dispositions"],
    "A repository per committing tree (I6)": [
        "tests/test_tree_repos.py::test_each_committing_tree_has_its_own_repository",
        "tests/test_tree_repos.py::test_leerie_takes_exactly_the_trees_own_branch"],
    "The workspace": [
        "tests/test_workspace_resolution.py::test_repo_flags_resolve_exactly_the_named_repositories",
        "tests/test_multi_repo_execution.py::test_state_holds_one_entry_per_repository"],
    "The union image": [
        "tests/test_launcher_union_image.py::test_setup_packages_are_unioned_sorted_and_deduplicated",
        "tests/test_launcher_union_image.py::test_two_own_dockerfiles_stop_the_launch_naming_both"],
    "Held-out sets at N>1": [
        "tests/test_acceptance_gate_per_repo.py::test_each_repositorys_sets_are_gated_and_repaired_in_it",
        "tests/test_settled_bar_per_repo.py::test_a_bar_not_holding_in_one_repository_ends_nothing"],
    "Workspace manifest is operator authority": [
        "tests/test_workspace_resolution.py::test_a_manifest_inside_a_work_tree_is_refused",
        "tests/test_workspace_resolution.py::test_a_manifest_is_used_only_once_trusted_and_only_as_trusted"],
    "Workspace epoch": [
        "tests/test_workspace_epoch.py::test_a_recorded_epoch_is_unequal_once_any_repo_moves",
        "tests/test_workspace_epoch.py::test_epoch_now_names_every_repository"],
    "Link step": [
        "tests/test_per_repo_measurement.py::test_a_go_link_reaches_every_command_in_the_tree",
        "tests/test_per_repo_measurement.py::test_a_failed_link_command_is_an_unverified_coupling"],
    "The run identifier": [
        "tests/test_container_entry_run_id.py::test_fresh_run_gets_the_container_id_injected",
        "tests/test_run_id.py::test_compute_run_branch_shape"],
    "The run branch as an integration buffer": [
        "tests/test_tree_repos.py::test_integration_merges_from_the_run_repository_and_takes_staging",
        "tests/test_branch_namespaces_dont_collide.py::test_run_branch_is_not_subtask_branch_ancestor"],
    "The run branch is the resume contract": [
        "tests/test_wave_integration_across_repos.py::test_a_crash_between_repositories_merges_only_what_is_missing",
        "tests/test_tree_repos.py::test_a_resume_takes_what_a_killed_worker_committed"],
    "Resumable planning — a per-phase checkpoint cursor, not a `waves` gate": [
        "tests/test_resume_planning_reentry.py::test_fresh_run_and_checkpointed_resume_produce_identical_waves",
        "tests/test_provision_survives_resume.py::test_a_kill_before_the_recipe_provisions_on_resume"],
    "Single owner per run dir": [
        "tests/test_state_per_run.py::test_state_lock_blocks_second_instance",
        "tests/test_state_per_run.py::test_state_lock_released_on_subprocess_exit"],
    "What leerie keeps is keyed on what it was made from": [
        "tests/test_base_image_keyed_by_inputs.py::test_two_releases_with_the_same_inputs_build_one_image",
        "tests/test_kept_tree_survives_resume.py::test_another_leerie_keeps_the_install",
        "tests/test_resolve_repo_image_tag.py::test_another_leerie_version_rebuilds_nothing",
        "tests/test_install_format_version.py::test_the_way_leerie_installs_is_the_one_its_number_names"],
    "A launch runs only the leerie code it started with": [
        "tests/test_launch_runs_its_own_code.py::test_an_upgrade_under_a_running_run_does_not_reach_it",
        "tests/test_launch_runs_its_own_code.py::test_an_install_that_changed_version_stops_the_launch"],
    "A run directory is continued only by a leerie of its layout": [
        "tests/test_run_layout.py::test_resume_of_an_old_layout_is_refused_and_leaves_it_untouched",
        "tests/test_run_layout.py::test_resume_of_a_newer_layout_is_refused",
        "tests/test_run_layout_migration.py::test_a_step_that_fails_stops_the_verb_and_records_nothing"],
    "A resumed run continues under the choices it was started with": [
        "tests/test_run_choices_on_resume.py::TestResumeContinuesTheRecordedChoices::test_a_plain_resume_runs_under_the_fresh_runs_choices",
        "tests/test_run_choices_on_resume.py::TestResumeContinuesTheRecordedChoices::test_a_resume_flag_overrides_and_is_recorded"],
    "Never a repository-global git operation": [
        "tests/test_worktree_run_scope.py::test_a_prune_never_reaches_another_runs_registration",
        "tests/test_repo_lock_is_portable.py::test_the_lock_excludes_another_process"],
    "Idle runs' worktrees are reaped at preflight": [
        "tests/test_worktree_reap.py::test_idle_dead_runs_lose_worktrees_only",
        "tests/test_worktree_reap.py::test_live_recent_and_self_runs_are_untouched"],
    "One task, one run": [
        "tests/test_duplicate_task_guard.py::TestTheGateActuallyRefuses::test_a_live_duplicate_stops_the_run",
        "tests/test_duplicate_task_guard.py::TestTheGateActuallyRefuses::test_a_finished_duplicate_proceeds"],
    "Why merge, not cherry-pick": [
        "tests/test_tree_repos.py::test_integration_merges_from_the_run_repository_and_takes_staging",
        "tests/test_settled_head_integration.py::test_a_no_op_merge_is_re_integrated_from_the_settled_head"],
    "Conflict resolution is behavioral, not textual": [
        "tests/test_json_key_merge.py::TestTryJsonKeyMerge::test_key_conflict_leaves_the_merge_for_the_integrator",
        "tests/test_integrate_wave_judge_gate.py::test_concrete_defect_backs_out_and_the_wave_continues"],
    "When integration cannot succeed": [
        "tests/test_integration_repair_loop.py::test_exhausted_rounds_back_out",
        "tests/test_integrate_wave_judge_gate.py::test_resolved_but_merge_not_committed_backs_out"],
    "Finalization": [
        "tests/test_host_finalize_sh.py::test_skips_when_already_pushed_and_origin_up_to_date",
        "tests/test_launcher_finalize_no_work.py::test_finalize_repushes_when_local_branch_ahead_of_origin"],
    "Credential strategy": [
        "tests/test_credential_precedence.py::test_env_var_wins_over_file",
        "tests/test_startup_refusal.py::test_a_refused_start_is_run_again_on_the_hosts_later_login"],
    "Cleanup on abnormal exit": [
        "tests/test_signal_cleanup.py::test_cleanup_no_purge_preserves_run_dir",
        "tests/test_signal_cleanup.py::test_cleanup_removes_worktrees_dir"],
    "Remote disk policy": [
        "tests/test_provision_volume.py::test_volume_created_when_disk_gb_set",
        "tests/test_provision_volume.py::test_destroy_machine_destroys_volume_when_set"],
    "EC2 runtime lifecycle": [
        "tests/test_ec2_launcher_kill.py::test_successful_kill_leaves_zero_non_terminated_instances_and_no_leaked_volumes",
        "tests/test_ec2_volume_reaping.py::test_terminate_instance_reaps_the_instance_and_leaves_no_leak"],
    "The §12 carve-out": [
        "tests/test_provision_recipe_validation.py::test_an_absolute_or_escaping_or_malformed_program_is_refused",
        "tests/test_provision_recipe_validation.py::test_sudo_in_argv0_is_rejected"],
    "Resume": [
        "tests/test_provision_survives_resume.py::test_finished_provisioning_is_not_redone",
        "tests/test_resume_planning_regression.py::test_completed_run_guard_returns_early_unchanged"],
    "Declared BLT commands": [
        "tests/test_resolve_blt.py::test_resolve_blt_partial_config_declared_wins_others_inferred",
        "tests/test_blt_discovery.py::test_resolve_blt_reads_the_discovered_commands_under_declared_ones"],
    "Per-repo container image": [
        "tests/test_repo_image_dockerfile.py::test_the_first_build_is_given_the_repositorys_bytes_unchanged",
        "tests/test_launcher_per_repo_image.py::test_build_repo_image_success"],
    "Auto-capture of repo dependencies": [
        "tests/test_capture_deps.py::TestCaptureRepoDeps::test_writes_setup_packages_on_new_repo",
        "tests/test_capture_deps.py::TestMergeSetupPackages::test_never_clobbers_user_narrowed_list"],
    "Browser-based test execution in the base image": [
        "tests/test_base_image_browser.py::test_headless_chromium_renders_a_page_as_the_leerie_user",
        "tests/test_base_image_browser.py::test_chromedriver_is_the_browsers_own_version"],
    "A database server in the base image": [
        "tests/test_heldout_sandbox_callers.py::test_f1_the_commands_own_server_runs_nothing_outside_its_grant",
        "tests/test_heldout_isolation.py::test_m2_tooling_that_reads_host_and_port_reaches_the_database"],
    "`leerie config` — host-side onramp": [
        "tests/test_config_verb.py::test_init_creates_config_toml",
        "tests/test_config_verb.py::test_bare_prints_build_lint_test"],
}


def section6_headings(text: str) -> list[str]:
    """The `### ` headings from `## 6.` up to `## 7.`: §6 and §6½."""
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.startswith(("## 6. ", "## 6½. "))
            continue
        if inside and line.startswith("### "):
            out.append(line[4:].strip())
    return out


# What only reads leerie's source: a test made of these passes whatever the
# code does.
_SOURCE_READS = {"getsource", "getsourcelines", "parse", "unparse"}


def _test_function(node_id: str) -> ast.FunctionDef | None:
    path, *names = node_id.split("::")
    tree = ast.parse((REPO_ROOT / path).read_text())
    scope: list[ast.stmt] = tree.body
    found = None
    for name in names:
        found = next((n for n in scope if isinstance(
            n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == name), None)
        if found is None:
            return None
        scope = found.body
    return found if isinstance(found, (ast.FunctionDef,
                                       ast.AsyncFunctionDef)) else None


def _only_reads_source(fn: ast.FunctionDef) -> bool:
    called = {c.func.attr if isinstance(c.func, ast.Attribute)
              else getattr(c.func, "id", "")
              for c in ast.walk(fn) if isinstance(c, ast.Call)}
    return bool(called & _SOURCE_READS)


def test_every_heading_has_a_test_and_every_entry_a_heading():
    headings = section6_headings(DESIGN.read_text())
    assert len(headings) == len(set(headings)), "a heading is repeated"
    missing = [h for h in headings if not SECTION6_TESTS.get(h)]
    stale = sorted(set(SECTION6_TESTS) - set(headings))
    assert missing == [], ("DESIGN §6/§6½ headings with no behavioural test "
                           f"in SECTION6_TESTS: {missing}")
    assert stale == [], ("SECTION6_TESTS entries whose heading is no longer "
                         f"in DESIGN §6/§6½: {stale}")


def test_every_mapped_test_exists_and_executes():
    absent, source_only = [], []
    for heading, node_ids in SECTION6_TESTS.items():
        for node_id in node_ids:
            fn = _test_function(node_id)
            if fn is None:
                absent.append(node_id)
            elif _only_reads_source(fn):
                source_only.append(node_id)
    assert absent == [], f"mapped tests that do not exist: {absent}"
    assert source_only == [], ("mapped tests that read leerie's source "
                               f"instead of running it: {source_only}")


def test_the_guard_sees_a_heading_with_no_test():
    """The guard itself can fail: a heading added under §6½ with no entry
    is reported, and a heading of another section is not §6's."""
    text = DESIGN.read_text()
    extra = text.replace("## 7. ", "### A new rule nothing tests\n\n## 7. ",
                         1)
    headings = section6_headings(extra)
    assert "A new rule nothing tests" in headings
    assert "A new rule nothing tests" not in SECTION6_TESTS
    assert not any(h.startswith("Context management") for h in headings)
