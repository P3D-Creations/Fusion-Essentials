"""Retention and forced-save policy for the Backup Manager - the two "what should happen" decisions.

Both modules are deliberately decision-only: retention returns a plan the caller then deletes from,
and save_policy returns an action the caller then performs. That split is what makes these tests
able to pin destructive behaviour without touching a file or a document.
"""

from datetime import datetime

import pytest

from backup_loader import load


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
