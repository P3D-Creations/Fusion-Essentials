"""Retention and forced-save policy for the Backup Manager - the two "what should happen" decisions.

Both modules are deliberately decision-only: retention returns a plan the caller then deletes from,
and save_policy returns an action the caller then performs. That split is what makes these tests
able to pin destructive behaviour without touching a file or a document.
"""

from datetime import datetime, timedelta

import pytest

from backup_loader import load

#: A fixed 'now' for the age-tiered tests. Injecting it is what makes an age policy testable at all -
#: the alternative is a suite whose result depends on the wall clock.
NOW = datetime(2026, 7, 20, 12, 0, 0)


@pytest.fixture
def retention():
    return load('retention')


@pytest.fixture
def policy():
    return load('save_policy')


def archive(retention, path, lineage, when, size=1000, name='Part'):
    return retention.ArchivedAutosave(
        archive_path=path, lineage_urn=lineage, document_name=name,
        saved_time=when, version_number=None, size_bytes=size,
    )


def at(day, hour=12):
    return datetime(2026, 7, day, hour, 0, 0)


class TestNormalizeKeepVersions:
    def test_words_for_indefinite_all_mean_keep_all(self, retention):
        for value in ('all', 'indefinite', 'indefinitely', 'forever', 'unlimited', '', None):
            assert retention.normalize_keep_versions(value) == retention.KEEP_ALL

    def test_a_number_is_the_limit(self, retention):
        assert retention.normalize_keep_versions('5') == 5
        assert retention.normalize_keep_versions(3) == 3

    def test_nonsense_and_negatives_fall_back_to_keep_all(self, retention):
        """If the setting cannot be read, the safe failure is to delete nothing."""
        for value in ('banana', -2, 0, object()):
            assert retention.normalize_keep_versions(value) == retention.KEEP_ALL


class TestPlanRetention:
    def test_keep_all_prunes_nothing(self, retention):
        entries = [archive(retention, f'a{i}', 'L1', at(i)) for i in range(1, 11)]
        plan = retention.plan_retention(entries, retention.KEEP_ALL)
        assert plan.prune == []
        assert len(plan.keep) == 10
        assert plan.bytes_reclaimed == 0

    def test_keeps_the_newest_n_per_document(self, retention):
        entries = [archive(retention, f'a{i}', 'L1', at(i)) for i in range(1, 6)]
        plan = retention.plan_retention(entries, 2)
        assert [e.archive_path for e in plan.keep] == ['a5', 'a4']
        assert sorted(e.archive_path for e in plan.prune) == ['a1', 'a2', 'a3']

    def test_limit_is_per_document_not_global(self, retention):
        """A busy day on one part must never evict the only archived copy of another."""
        busy = [archive(retention, f'busy{i}', 'L1', at(i)) for i in range(1, 6)]
        lonely = [archive(retention, 'lonely', 'L2', at(1))]
        plan = retention.plan_retention(busy + lonely, 2)
        assert 'lonely' in [e.archive_path for e in plan.keep]
        assert 'lonely' not in [e.archive_path for e in plan.prune]

    def test_documents_are_grouped_by_lineage_not_by_name(self, retention):
        """Two different documents may share a display name; only the lineage URN separates them."""
        a = [archive(retention, f'a{i}', 'L1', at(i), name='Bracket') for i in range(1, 4)]
        b = [archive(retention, f'b{i}', 'L2', at(i), name='Bracket') for i in range(1, 4)]
        plan = retention.plan_retention(a + b, 1)
        assert sorted(e.archive_path for e in plan.keep) == ['a3', 'b3']

    def test_never_prunes_the_last_copy_even_at_limit_one(self, retention):
        plan = retention.plan_retention([archive(retention, 'only', 'L1', at(1))], 1)
        assert plan.prune == []
        assert [e.archive_path for e in plan.keep] == ['only']

    def test_unidentified_archives_are_never_pruned(self, retention):
        """An archive with no lineage cannot be shown redundant, so it stays - disk is the cheap loss."""
        entries = [archive(retention, f'x{i}', None, at(i)) for i in range(1, 6)]
        plan = retention.plan_retention(entries, 1)
        assert plan.prune == []
        assert 'no document identity' in plan.reason

    def test_reports_bytes_that_would_be_reclaimed(self, retention):
        entries = [archive(retention, f'a{i}', 'L1', at(i), size=500) for i in range(1, 5)]
        assert retention.plan_retention(entries, 1).bytes_reclaimed == 1500

    def test_entries_without_a_timestamp_sort_oldest_and_prune_first(self, retention):
        dated = archive(retention, 'dated', 'L1', at(5))
        undated = archive(retention, 'undated', 'L1', None)
        plan = retention.plan_retention([undated, dated], 1)
        assert [e.archive_path for e in plan.keep] == ['dated']
        assert [e.archive_path for e in plan.prune] == ['undated']

    def test_same_timestamp_ties_break_deterministically(self, retention):
        entries = [archive(retention, name, 'L1', at(3)) for name in ('b', 'a', 'c')]
        first = retention.plan_retention(entries, 1)
        second = retention.plan_retention(list(reversed(entries)), 1)
        assert [e.archive_path for e in first.prune] == [e.archive_path for e in second.prune]


def aged(retention, path, days, lineage='L1', size=1000):
    """One archive of a given age in days, relative to NOW."""
    return archive(retention, path, lineage, NOW - timedelta(days=days), size=size)


def plan_auto(retention, entries, **knobs):
    return retention.plan_retention(entries, 'auto', policy=knobs or None, now=NOW)


def kept_paths(plan):
    return sorted(e.archive_path for e in plan.keep)


def pruned_paths(plan):
    return sorted(e.archive_path for e in plan.prune)


class TestNormalizeTieredSelection:
    def test_auto_words_select_the_tiered_policy(self, retention):
        for value in ('auto', 'Auto', 'tiered', 'Auto (tiered)', 'automatic'):
            assert retention.normalize_keep_versions(value) == retention.KEEP_TIERED

    def test_auto_is_not_confused_with_a_count_or_with_keep_all(self, retention):
        assert retention.normalize_keep_versions('10') == 10
        assert retention.normalize_keep_versions('all') == retention.KEEP_ALL


class TestNormalizeTieredPolicy:
    def test_none_gives_the_documented_defaults(self, retention):
        policy = retention.normalize_tiered_policy(None)
        assert (policy.keep_all_days, policy.month_copies, policy.year_copies,
                policy.forever_copies) == (3.0, 8, 2, 4)

    def test_each_knob_falls_back_independently(self, retention):
        """One unreadable dropdown must not silently re-tune the other three."""
        policy = retention.normalize_tiered_policy(
            {'keep_all_days': 'banana', 'month_copies': '12', 'year_copies': -1,
             'forever_copies': '6'})
        assert policy.keep_all_days == 3.0        # fell back
        assert policy.year_copies == 2            # fell back
        assert policy.month_copies == 12          # honoured
        assert policy.forever_copies == 6         # honoured

    def test_zero_is_a_legal_band_budget_but_not_a_legal_floor(self, retention):
        policy = retention.normalize_tiered_policy({'month_copies': 0, 'always_keep': 0})
        assert policy.month_copies == 0
        assert policy.always_keep == retention.MIN_ALWAYS_KEPT

    def test_the_always_keep_floor_can_be_raised_but_never_lowered(self, retention):
        assert retention.normalize_tiered_policy({'always_keep': 9}).always_keep == 9
        assert retention.normalize_tiered_policy({'always_keep': 1}).always_keep >= 3
        assert retention.MIN_ALWAYS_KEPT >= 3

    def test_a_policy_round_trips_through_normalize_unchanged(self, retention):
        policy = retention.normalize_tiered_policy({'keep_all_days': 7, 'month_copies': 4})
        assert retention.normalize_tiered_policy(policy) == policy


class TestTieredSafetyFloor:
    def test_the_newest_three_survive_however_old_they_are(self, retention):
        """The corrupt-file scenario: if the newest archive is unreadable the user needs a previous
        one, and one fallback is not enough - so age alone may never empty a document's history."""
        entries = [aged(retention, f'old{i:02d}', 2000 + i * 30) for i in range(12)]
        plan = plan_auto(retention, entries)
        assert {'old00', 'old01', 'old02'} <= set(kept_paths(plan))
        reasons = {d.archive_path: d.reason for d in plan.decisions}
        assert 'always kept' in reasons['old02']

    def test_history_is_never_fully_emptied_even_with_every_band_set_to_zero(self, retention):
        entries = [aged(retention, f'a{i}', 10 + i * 40) for i in range(20)]
        plan = plan_auto(retention, entries, keep_all_days=0, month_copies=0, year_copies=0,
                         forever_copies=0)
        assert len(plan.keep) >= 3
        assert plan.prune                                   # it did still thin
        assert set(kept_paths(plan)) & set(pruned_paths(plan)) == set()

    def test_a_single_ancient_copy_is_never_the_one_that_goes(self, retention):
        plan = plan_auto(retention, [aged(retention, 'only', 4000)])
        assert plan.prune == []
        assert kept_paths(plan) == ['only']

    def test_the_floor_is_per_document_not_across_the_whole_archive(self, retention):
        busy = [aged(retention, f'b{i}', 100 + i) for i in range(30)]
        lonely = [aged(retention, 'lonely', 3000, lineage='L2')]
        plan = plan_auto(retention, busy + lonely)
        assert 'lonely' in kept_paths(plan)


class TestTieredBands:
    def test_everything_inside_the_keep_all_window_survives_untouched(self, retention):
        """Ten copies in one busy afternoon, all two days old: the recent window does not thin."""
        entries = [aged(retention, f'f{i}', 2.0 + i * 0.01) for i in range(10)]
        plan = plan_auto(retention, entries, keep_all_days=3)
        assert plan.prune == []

    def test_the_keep_all_boundary_is_inclusive(self, retention):
        """Exactly at the edge is still 'recent' - an off-by-one here silently thins today's work."""
        recent = [aged(retention, f'r{i}', i * 0.1) for i in range(3)]     # soaks up the floor
        entries = recent + [aged(retention, 'edge', 3.0), aged(retention, 'past_edge', 3.0001)]
        plan = plan_auto(retention, entries, keep_all_days=3, month_copies=8)
        reasons = {d.archive_path: d.reason for d in plan.decisions}
        assert 'keep-everything window' in reasons['edge']
        assert 'month tier' in reasons['past_edge']

    def test_a_cluster_inside_one_month_slice_collapses_to_its_newest(self, retention):
        """Thinning, not truncation: twenty copies from one hour are one copy's worth of history."""
        entries = [aged(retention, 'anchor0', 0.1), aged(retention, 'anchor1', 0.2),
                   aged(retention, 'anchor2', 0.3)]
        entries += [aged(retention, f'burst{i:02d}', 10.0 + i * 0.001) for i in range(20)]
        plan = plan_auto(retention, entries, keep_all_days=3, month_copies=8)
        survivors = [p for p in kept_paths(plan) if p.startswith('burst')]
        assert survivors == ['burst00']                 # the newest of the cluster
        assert len(pruned_paths(plan)) == 19

    def test_copies_spread_across_the_month_keep_their_spread(self, retention):
        entries = [aged(retention, f'd{i:02d}', float(i)) for i in range(4, 30)]
        plan = plan_auto(retention, entries, keep_all_days=3, month_copies=8)
        assert len([p for p in kept_paths(plan) if p.startswith('d')]) >= 8

    def test_the_month_and_year_bands_meet_at_thirty_days(self, retention):
        assert retention.MONTH_DAYS == 30.0
        recent = [aged(retention, f'r{i}', float(i)) for i in range(3)]   # soaks up the floor
        entries = recent + [aged(retention, 'in_month', 30.0), aged(retention, 'in_year', 30.5)]
        plan = plan_auto(retention, entries, month_copies=1, year_copies=1)
        reasons = {d.archive_path: d.reason for d in plan.decisions}
        assert 'month tier' in reasons['in_month']
        assert 'year tier' in reasons['in_year']

    def test_the_year_and_forever_bands_meet_at_three_hundred_and_sixty_five_days(self, retention):
        assert retention.YEAR_DAYS == 365.0
        recent = [aged(retention, f'r{i}', float(i)) for i in range(3)]
        entries = recent + [aged(retention, 'year_edge', 365.0), aged(retention, 'forever', 366.0)]
        plan = plan_auto(retention, entries, year_copies=1, forever_copies=1)
        reasons = {d.archive_path: d.reason for d in plan.decisions}
        assert 'year tier' in reasons['year_edge']
        assert 'forever tier' in reasons['forever']

    def test_the_oldest_copy_of_all_is_kept_forever(self, retention):
        """'Forever' that can drop the historical anchor is not forever."""
        recent = [aged(retention, f'r{i}', float(i)) for i in range(3)]
        ancient = [aged(retention, f'a{i:02d}', 400.0 + i * 5) for i in range(40)]
        plan = plan_auto(retention, recent + ancient, forever_copies=2)
        assert 'a39' in kept_paths(plan)             # the oldest of the ancient band
        assert plan.prune                            # and it really did thin the rest

    def test_a_band_budget_of_zero_prunes_that_band_but_not_the_anchors(self, retention):
        recent = [aged(retention, f'r{i}', float(i)) for i in range(3)]
        middle = [aged(retention, f'm{i}', 40.0 + i) for i in range(6)]
        plan = plan_auto(retention, recent + middle, year_copies=0)
        assert kept_paths(plan) == ['r0', 'r1', 'r2']
        assert pruned_paths(plan) == ['m0', 'm1', 'm2', 'm3', 'm4', 'm5']


class TestTieredRefusals:
    def test_an_archive_with_no_timestamp_is_kept_rather_than_guessed_at(self, retention):
        recent = [aged(retention, f'r{i}', float(i)) for i in range(3)]
        undated = archive(retention, 'undated', 'L1', None)
        plan = plan_auto(retention, recent + [undated])
        assert 'undated' in kept_paths(plan)
        reasons = {d.archive_path: d.reason for d in plan.decisions}
        assert 'age cannot be established' in reasons['undated']

    def test_unidentified_archives_are_still_never_pruned(self, retention):
        entries = [archive(retention, f'x{i}', None, NOW - timedelta(days=900 + i))
                   for i in range(10)]
        plan = plan_auto(retention, entries)
        assert plan.prune == []
        assert 'no document identity' in plan.reason

    def test_a_future_timestamp_is_treated_as_brand_new_not_as_negative_age(self, retention):
        entries = [aged(retention, f'r{i}', float(i)) for i in range(3)]
        entries.append(aged(retention, 'skewed', -5.0))
        plan = plan_auto(retention, entries)
        assert 'skewed' in kept_paths(plan)

    def test_two_documents_are_thinned_independently(self, retention):
        a = [aged(retention, f'a{i:02d}', 100.0 + i, lineage='L1') for i in range(20)]
        b = [aged(retention, f'b{i:02d}', 100.0 + i, lineage='L2') for i in range(20)]
        plan = plan_auto(retention, a + b)
        assert len([p for p in kept_paths(plan) if p.startswith('a')]) == \
            len([p for p in kept_paths(plan) if p.startswith('b')])


class TestPlanDecisions:
    def test_every_archive_gets_exactly_one_decision(self, retention):
        entries = [aged(retention, f'a{i:02d}', float(i) * 20) for i in range(20)]
        plan = plan_auto(retention, entries)
        assert len(plan.decisions) == len(entries)
        assert sorted(d.archive_path for d in plan.decisions) == sorted(e.archive_path
                                                                       for e in entries)

    def test_every_prune_carries_a_reason_the_log_can_print(self, retention):
        """A delete with no stated reason is indistinguishable from a bug."""
        entries = [aged(retention, f'a{i:02d}', 100.0 + i * 0.001) for i in range(20)]
        plan = plan_auto(retention, entries)
        pruned = {d.archive_path: d.reason for d in plan.decisions if not d.keep}
        assert pruned
        assert set(pruned) == set(pruned_paths(plan))
        for path, reason in pruned.items():
            assert reason.strip()
            assert reason.isascii(), f'{path}: reason is not pure ASCII'

    def test_the_decision_flag_agrees_with_the_partition(self, retention):
        entries = [aged(retention, f'a{i:02d}', float(i) * 11) for i in range(30)]
        plan = plan_auto(retention, entries)
        by_flag = {d.archive_path for d in plan.decisions if d.keep}
        assert by_flag == set(kept_paths(plan))

    def test_the_count_and_keep_all_modes_report_decisions_too(self, retention):
        entries = [archive(retention, f'a{i}', 'L1', at(i)) for i in range(1, 6)]
        for mode in (2, retention.KEEP_ALL):
            plan = retention.plan_retention(entries, mode)
            assert len(plan.decisions) == 5
            assert all(d.reason for d in plan.decisions)

    def test_the_plan_reason_names_all_four_knobs(self, retention):
        plan = plan_auto(retention, [aged(retention, 'a', 1.0)], keep_all_days=7, month_copies=12,
                         year_copies=3, forever_copies=2)
        for token in ('7 days', '12 per month', '3 per year', '2 forever'):
            assert token in plan.reason

    def test_the_same_input_always_produces_the_same_plan(self, retention):
        entries = [aged(retention, f'a{i:02d}', float(i) * 13) for i in range(25)]
        first = plan_auto(retention, entries)
        second = plan_auto(retention, list(reversed(entries)))
        assert pruned_paths(first) == pruned_paths(second)

    def test_bytes_reclaimed_counts_only_what_would_actually_be_deleted(self, retention):
        entries = [aged(retention, f'a{i:02d}', 100.0 + i * 0.001, size=700) for i in range(10)]
        plan = plan_auto(retention, entries)
        assert plan.bytes_reclaimed == 700 * len(plan.prune)


class TestNormalizeMaxMinutes:
    def test_off_words_and_zero_disable_the_watchdog(self, policy):
        for value in ('off', 'never', 'disabled', '0', '', None):
            assert policy.normalize_max_minutes(value) == 0.0

    def test_a_number_is_minutes(self, policy):
        assert policy.normalize_max_minutes('15') == 15.0

    def test_nonsense_disables_rather_than_guessing(self, policy):
        """A misread setting must not start forcing saves on a cadence nobody chose."""
        assert policy.normalize_max_minutes('soon') == 0.0
        assert policy.normalize_max_minutes(-5) == 0.0


def state(policy, **overrides):
    base = dict(
        key='doc-1', name='Bracket', is_modified=True, is_saved=True,
        last_saved_at=0.0, last_autosaved_at=None, first_seen_dirty_at=None,
    )
    base.update(overrides)
    return policy.DocumentState(**base)


class TestDecide:
    def test_unmodified_document_is_never_saved(self, policy):
        """Fusion's own modified indicator is the authority - a clean save would mint an empty version."""
        decision = policy.decide(state(policy, is_modified=False), now=99999, max_minutes=1)
        assert decision.action == policy.ACTION_SKIP
        assert 'unmodified' in decision.reason

    def test_watchdog_off_skips_everything(self, policy):
        decision = policy.decide(state(policy), now=99999, max_minutes=0)
        assert decision.action == policy.ACTION_SKIP
        assert 'turned off' in decision.reason

    def test_not_yet_due_reports_the_remaining_time(self, policy):
        decision = policy.decide(state(policy), now=60, max_minutes=10)
        assert decision.action == policy.ACTION_SKIP
        assert 'until due' in decision.reason

    def test_overdue_and_idle_saves(self, policy):
        decision = policy.decide(state(policy), now=1200, max_minutes=10)
        assert decision.action == policy.ACTION_SAVE
        assert decision.seconds_since_checkpoint == 1200

    def test_an_autosave_also_restarts_the_clock(self, policy):
        """Either kind of checkpoint counts - the user only cares how much work is exposed."""
        decision = policy.decide(
            state(policy, last_saved_at=0.0, last_autosaved_at=1100.0), now=1200, max_minutes=10)
        assert decision.action == policy.ACTION_SKIP

    def test_busy_fusion_defers_rather_than_saving_mid_command(self, policy):
        decision = policy.decide(state(policy), now=1200, max_minutes=10,
                                 fusion_busy=True, busy_detail='ExtrudeCommand open')
        assert decision.action == policy.ACTION_DEFER
        assert 'ExtrudeCommand open' in decision.reason

    def test_never_saved_document_is_refused_not_guessed_at(self, policy):
        """save() cannot create it; picking a name and folder is the user's call, not the watchdog's."""
        decision = policy.decide(state(policy, is_saved=False), now=1200, max_minutes=10)
        assert decision.action == policy.ACTION_REFUSE
        assert 'name and a folder' in decision.reason

    def test_no_reference_time_means_not_measurable_rather_than_overdue(self, policy):
        decision = policy.decide(
            state(policy, last_saved_at=None, last_autosaved_at=None, first_seen_dirty_at=None),
            now=99999, max_minutes=1)
        assert decision.action == policy.ACTION_SKIP
        assert decision.seconds_since_checkpoint is None

    def test_first_seen_dirty_is_used_when_no_save_time_is_known(self, policy):
        decision = policy.decide(
            state(policy, last_saved_at=None, first_seen_dirty_at=0.0), now=1200, max_minutes=10)
        assert decision.action == policy.ACTION_SAVE


class TestVerifySaved:
    def test_save_returning_false_is_a_failure(self, policy):
        ok, message = policy.verify_saved(before_modified=True, after_modified=True,
                                          save_returned=False)
        assert not ok and 'returned false' in message

    def test_still_modified_after_a_true_return_is_a_failure(self, policy):
        """Live-observed: a document open as another document's reference reports success and saves
        nothing. The modified flag clearing is the only trustworthy evidence."""
        ok, message = policy.verify_saved(before_modified=True, after_modified=True,
                                          save_returned=True)
        assert not ok
        assert 'still modified' in message

    def test_cleared_modified_flag_confirms_the_save(self, policy):
        ok, message = policy.verify_saved(before_modified=True, after_modified=False,
                                          save_returned=True)
        assert ok and 'no longer modified' in message
