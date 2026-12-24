"""Hardware-free tests for low-cost temporal sign confirmation."""

import unittest

from traffic_sign_detector.temporal_tracker import TemporalSignTracker


class TemporalSignTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = TemporalSignTracker()

    @staticmethod
    def candidate(class_id=1, box=((10, 10), (50, 50))):
        return {"sign_type": class_id, "coordinate": box}

    def test_requires_two_matching_observations_before_confirmation(self):
        first = self.tracker.update([self.candidate()], timestamp=1.00)[0]
        second = self.tracker.update([self.candidate()], timestamp=1.05)[0]
        self.assertFalse(first["confirmed"])
        self.assertEqual(first["status"], "pending")
        self.assertTrue(second["confirmed"])
        self.assertEqual(second["hits"], 2)
        self.assertEqual(first["track_id"], second["track_id"])

    def test_allows_one_missed_frame_inside_two_of_three_window(self):
        self.tracker.update([self.candidate()], timestamp=2.00)
        self.tracker.update([], timestamp=2.03)
        third = self.tracker.update([self.candidate()], timestamp=2.06)[0]
        self.assertTrue(third["confirmed"])
        self.assertEqual(third["hits"], 2)

    def test_distant_same_class_objects_do_not_share_a_track(self):
        first = self.tracker.update(
            [self.candidate(box=((0, 0), (30, 30)))], timestamp=3.00
        )[0]
        second = self.tracker.update(
            [self.candidate(box=((180, 90), (210, 120)))], timestamp=3.05
        )[0]
        self.assertNotEqual(first["track_id"], second["track_id"])
        self.assertFalse(second["confirmed"])

    def test_class_change_starts_a_new_track(self):
        first = self.tracker.update([self.candidate(1)], timestamp=4.00)[0]
        second = self.tracker.update([self.candidate(2)], timestamp=4.05)[0]
        self.assertNotEqual(first["track_id"], second["track_id"])
        self.assertFalse(second["confirmed"])

    def test_expired_time_gap_resets_confirmation_history(self):
        self.tracker.update([self.candidate()], timestamp=5.00)
        second = self.tracker.update([self.candidate()], timestamp=6.00)[0]
        self.assertFalse(second["confirmed"])
        self.assertEqual(second["hits"], 1)

    def test_active_track_memory_is_bounded(self):
        candidates = [
            self.candidate(1, ((index * 40, 0), (index * 40 + 20, 20)))
            for index in range(40)
        ]
        states = self.tracker.update(candidates, timestamp=7.00)
        self.assertEqual(len(states), len(candidates))
        self.assertLessEqual(self.tracker.active_track_count, 24)
        self.assertTrue(any(state["status"] == "capacity_limited" for state in states))


if __name__ == "__main__":
    unittest.main()
