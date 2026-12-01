"""联映编排端到端不变量：必看题材门槛、场次时长、迟到退订与部分授权。

被测对象是 scenarios/joint_screening/run_joint_program.py，它复用引擎
M1-M6（screening_terms -> print_licenses -> genre_postings ->
projection_windows -> marquee_mix -> block_program）并叠加联映装箱规则。
"""
import sys
import unittest
from pathlib import Path

_SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios" / "joint_screening"
sys.path.insert(0, str(_SCENARIO_DIR))

import run_joint_program as joint  # noqa: E402


class JointScreeningProgram(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = joint.load_fixture()
        cls.actor = joint.joint_actor(cls.fixture)
        cls.block = cls.fixture["request"]["context"]["block_minutes"]
        cls.turnover = cls.fixture["request"]["context"]["turnover_minutes"]

    def by_name(self, name):
        return next(s for s in joint.main_results(self.fixture, self.actor)
                    if s["scenario"] == name)

    def assert_within_block(self, arrangement, block):
        for entry in arrangement["schedule"]:
            self.assertLessEqual(entry["end_minute"], block)
        for previous, current in zip(arrangement["schedule"], arrangement["schedule"][1:]):
            self.assertEqual(current["start_minute"],
                             previous["end_minute"] + self.turnover)

    def test_baseline_only_small_school_guarded_arrangement_is_issuable(self):
        result = self.by_name("baseline-before-unsubscribe")
        popular, guarded = (result["arrangements"]["popular_features_first"],
                            result["arrangements"]["small_school_shorts_guarded"])
        # 热门长片排法挤掉了 animation/archives/science 三所小校的必看短片
        self.assertFalse(popular["all_commitments_met"])
        self.assertIn("reel-doc-feature", popular["titles"])
        self.assertEqual(set(popular["missing_required_genres"]),
                         {"animation", "archives", "science"})
        # 保小片排法覆盖全部必看题材，因此成为唯一可签发排法
        self.assertTrue(guarded["all_commitments_met"])
        self.assertEqual(guarded["missing_required_genres"], [])
        self.assertEqual(result["joint_decision"]["status"], "schedule-mobile-screening")
        self.assertEqual(result["joint_decision"]["recommended_arrangement"],
                         "small_school_shorts_guarded")
        self.assert_within_block(guarded, self.block)
        # 部分授权与 16mm 拷贝都不在联映候选池
        self.assertNotIn("reel-drama-feature-partial", result["eligible_pool"])
        self.assertNotIn("reel-anim-16mm", result["eligible_pool"])
        self.assertEqual(result["gate_exclusions"], {"device-unavailable": 1})

    def test_when_both_arrangements_meet_commitments_votes_decide(self):
        result = self.by_name("roomier-block-both-valid-votes-decide")
        popular, guarded = (result["arrangements"]["popular_features_first"],
                            result["arrangements"]["small_school_shorts_guarded"])
        self.assertTrue(popular["all_commitments_met"])
        self.assertTrue(guarded["all_commitments_met"])
        self.assertGreater(popular["satisfied_point_votes"],
                           guarded["satisfied_point_votes"])
        self.assertEqual(result["joint_decision"]["recommended_arrangement"],
                         "popular_features_first")
        self.assert_within_block(popular, 180)

    def test_late_unsubscribe_removes_print_and_its_votes_before_issuance(self):
        result = self.by_name("late-unsubscribe-before-issuance")
        withdrawn = result["event"]["withdraw_id"]
        self.assertFalse(result["withdrawn_print_still_in_pool"])
        self.assertNotIn(withdrawn, result["eligible_pool"])
        # 96 票长片退订后，两套排法的满足票数都回落且不再包含该拷贝
        for arrangement in result["arrangements"].values():
            self.assertNotIn(withdrawn, arrangement["titles"])
            self.assertLessEqual(arrangement["satisfied_point_votes"], 124)
            self.assertTrue(arrangement["all_commitments_met"])
            self.assert_within_block(arrangement, self.block)
        self.assertEqual(result["joint_decision"]["status"], "schedule-mobile-screening")

    def test_missing_mandatory_genre_forces_manual_review(self):
        result = self.by_name("mandatory-genre-lost-pending-coordination")
        self.assertEqual(result["joint_decision"]["status"], "manual-review")
        self.assertEqual(result["joint_decision"]["reason"], "required-genre-uncovered")
        self.assertIsNone(result["joint_decision"]["recommended_arrangement"])
        for arrangement in result["arrangements"].values():
            self.assertFalse(arrangement["all_commitments_met"])
            self.assertIn("science", arrangement["missing_required_genres"])

    def test_withdrawal_event_beyond_publication_boundary_is_quarantined(self):
        result = self.by_name("withdrawal-event-beyond-boundary-quarantined")
        self.assertTrue(result["print_retained"])
        self.assertEqual(result["quarantine"]["reasons"],
                         {"event beyond publication boundary": 1})

    def test_partial_authorization_print_never_enters_joint_pool(self):
        result = self.by_name("partial-authorization-excluded-from-joint-program")
        self.assertFalse(result["visible_to_joint_desk"])
        self.assertTrue(result["visible_to_authorized_school_desk"])
        self.assertNotIn(result["restricted_print"], result["joint_desk_eligible_pool"])


if __name__ == "__main__":
    unittest.main()
