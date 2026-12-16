"""Tests for the ASR and human-recognition summary pipeline."""

from ast import For
import json
import math
import os
import sqlite3
from unittest import mock

from absl.testing import absltest
import pandas as pd

import summarize_asr as sa


class SummarizeAsrTest(absltest.TestCase):

    def test_read_subject_lists(self):
        path = os.path.join(self.create_tempdir().full_path, "subjects.csv")
        header = "Subject ID,QS_5dB_Lists,WIN_List\n"
        with open(path, "w", encoding="utf-8") as file:
            file.write(header + 'A1S1,"5, 9",52\nA2S2,,21\n')
        self.assertEqual(
            sa.read_subject_lists(path),
            {"A1S1": {"quick": {5, 9}, "win": {52}},
             "A2S2": {"quick": set(), "win": {21}}},
        )
        for contents, error in (
            (header, "contains no subjects"),
            ("Subject ID,WIN_List\nA1S1,52\n", "missing columns"),
            (header + ",5,52\n", "Missing Subject ID"),
            (header + "A1S1,5,52\nA1S1,9,21\n", "Duplicate Subject ID"),
            (header + 'A1S1,"5,",52\n', "Invalid QS_5dB_Lists"),
            (header + "A1S1,5,2.5\n", "Invalid WIN_List"),
        ):
            with self.subTest(contents=contents):
                with open(path, "w", encoding="utf-8") as file:
                    file.write(contents)
                with self.assertRaisesRegex(ValueError, error):
                    sa.read_subject_lists(path)
        with self.assertRaises(OSError):
            sa.read_subject_lists(path + ".missing")

    def test_subject_lists_filter_scoring_and_coverage(self):
        db_path = os.path.join(self.create_tempdir().full_path, "subject_lists.db")
        with sqlite3.connect(db_path) as connection:
            connection.executescript(
                """
                CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);
                CREATE TABLE audio_trials (
                    id INTEGER PRIMARY KEY, project TEXT, lang TEXT, snr REAL,
                    filename TEXT, answer TEXT, trial_number INTEGER
                );
                CREATE TABLE audio_results (id INTEGER PRIMARY KEY, subject INTEGER, trial INTEGER, reply_filename TEXT);
                CREATE TABLE audio_asr (ref INTEGER, data TEXT);
                CREATE TABLE audio_annotations (ref INTEGER, data TEXT);
                CREATE TABLE review_annotations (ref INTEGER, labeler INTEGER, data TEXT);
                INSERT INTO users VALUES (1, 'A1S1'), (2, 'A2S2'), (3, 'unlisted');
                INSERT INTO audio_trials VALUES
                    (20, 'quick', 'en', 5, 'test.wav', 'cat', 5),
                    (21, 'quick', 'en', 10, 'test.wav', 'cat', 9),
                    (22, 'quick', 'en', 5, 'test.wav', 'cat', 10),
                    (23, 'win', 'en', 4, 'test.wav', 'cat', 52),
                    (24, 'win', 'en', 4, 'test.wav', 'cat', 21),
                    (25, 'cnc', 'en', 5, 'test.wav', 'cat', 1);
                INSERT INTO audio_results VALUES
                    (30, 1, 20, 'r'), (31, 1, 21, 'r'), (32, 1, 22, 'r'),
                    (33, 1, 23, 'r'), (34, 1, 24, 'r'), (35, 1, 25, 'r'),
                    (36, 2, 20, 'r'), (37, 2, 24, 'r'), (38, 3, 20, 'r'),
                    (39, 1, 20, 'r'), (40, 3, 25, 'r');
                INSERT INTO audio_asr
                    SELECT id, '{"text":"cat"}' FROM audio_results WHERE id != 39;
                """
            )
        selections = {
            "A1S1": {"quick": {5, 9}, "win": {52}},
            "A2S2": {"quick": set(), "win": {21}},
        }
        kwargs = {"subject_lists": selections}
        records = sa.fetch_detail_records(db_path, set(), {}, **kwargs)
        self.assertEqual([row["in_booth_id"] for row in records], [30, 31, 33, 35, 37])
        state = sa.summarize_database_state(db_path, set(), **kwargs)
        self.assertEqual(state["result_utterances"], 6)
        self.assertEqual(state["asr_utterances"], 5)
        self.assertEqual(
            [row["in_booth_id"] for row in sa.fetch_detail_records(db_path, set(), {}, project="quick", **kwargs)],
            [30, 31],
        )
        self.assertEqual(sa.summarize_database_state(db_path, set(), project="win", **kwargs)["result_utterances"], 2)
        self.assertLen(sa.fetch_detail_records(db_path, set(), {}), 10)
        self.assertEmpty(sa.fetch_detail_records(db_path, set(), {}, subject_lists={}))

    def test_valid_users_filter_applies_to_scoring_and_coverage(self):
        db_path = os.path.join(self.create_tempdir().full_path, "valid_users.db")
        with sqlite3.connect(db_path) as connection:
            connection.executescript(
                """
                CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);
                CREATE TABLE audio_trials (
                    id INTEGER PRIMARY KEY, project TEXT, lang TEXT, snr REAL,
                    filename TEXT, answer TEXT
                );
                CREATE TABLE audio_results (id INTEGER PRIMARY KEY, subject INTEGER, trial INTEGER, reply_filename TEXT);
                CREATE TABLE audio_asr (ref INTEGER, data TEXT);
                CREATE TABLE audio_annotations (ref INTEGER, data TEXT);
                CREATE TABLE review_annotations (ref INTEGER, labeler INTEGER, data TEXT);
                INSERT INTO users VALUES
                    (1, 'A1S1'), (2, 'A2P2'), (3, 'test'), (4, 'a1s1'),
                    (10, 'professional');
                INSERT INTO audio_trials VALUES
                    (20, 'quick', 'en', 5, 'test.wav', 'cat'),
                    (21, 'win', 'en', 4, 'test.wav', 'cat'),
                    (22, 'quick', 'es', 5, 'test.wav', 'cat');
                INSERT INTO audio_results VALUES
                    (30, 1, 20, 'recording'), (31, 2, 20, 'recording'), (32, 3, 20, 'recording'), (33, 4, 20, 'recording'),
                    (34, 1, 21, 'recording'), (35, 1, 22, 'recording'), (36, 1, 20, 'recording');
                INSERT INTO audio_asr VALUES
                    (30, '{"text":"cat"}'), (31, '{"text":"cat"}'),
                    (32, '{"text":"cat"}'), (33, '{"text":"cat"}'),
                    (34, '{"text":"cat"}'), (35, '{"text":"cat"}');
                INSERT INTO audio_annotations VALUES (30, '[true]');
                INSERT INTO review_annotations VALUES (30, 10, '[true]');
                """
            )
        raters = {"professional"}
        records = sa.fetch_detail_records(db_path, raters, {})
        self.assertLen(records, 6)
        self.assertEqual(sa.summarize_database_state(db_path, raters)["result_utterances"], 7)
        records = sa.fetch_detail_records(
            db_path, raters, {}, project="quick", language="en", valid_users={"A1S1"}
        )
        self.assertEqual([record["in_booth_id"] for record in records], [30])
        self.assertEqual(
            sa.summarize_database_state(
                db_path, raters, project="quick", language="en", valid_users={"A1S1"}
            ),
            {
                "result_utterances": 2,
                "asr_utterances": 1,
                "in_booth_utterances": 1,
                "professional_rater_utterances": 1,
                "missing_professional_rater_utterances": 0,
            },
        )
        for usernames in (set(), {"unknown", "' OR 1=1 --"}):
            self.assertEmpty(sa.fetch_detail_records(db_path, raters, {}, valid_users=usernames))
            self.assertEqual(
                sa.summarize_database_state(db_path, raters, valid_users=usernames)["result_utterances"],
                0,
            )

    def test_output_names_include_resolved_test_name(self):
        one_project = pd.DataFrame({"project": ["quick", "quick"]})
        multiple_projects = pd.DataFrame({"project": ["quick", "win"]})

        self.assertEqual(sa.resolve_test_name("quick", multiple_projects), "quick")
        self.assertEqual(sa.resolve_test_name("", one_project), "quick")
        self.assertEqual(sa.resolve_test_name("", multiple_projects), "all")
        self.assertEqual(
            sa.resolve_output_path("recognition_{test_name}_srts.csv", "quick"),
            "recognition_quick_srts.csv",
        )
        self.assertEqual(sa.resolve_output_path("custom/results.csv", "quick"), "custom/results.csv")

    def test_output_directory_applies_only_to_relative_paths(self):
        self.assertEqual(
            sa.resolve_output_path("recognition_{test_name}_srts.csv", "quick", "results/large"),
            "results/large/recognition_quick_srts.csv",
        )
        self.assertEqual(
            sa.resolve_output_path("nested/report.txt", "quick", "results"),
            "results/nested/report.txt",
        )
        self.assertEqual(
            sa.resolve_output_path("/tmp/recognition_{test_name}.csv", "win", "results"),
            "/tmp/recognition_win.csv",
        )

    def test_quick_subject_snr_plot_uses_group_means_and_consistent_colors(self):
        dataframe = pd.DataFrame([
            {"subject_id": 1, "subject_username": "A1", "project": "quick", "snr": 5,
             "in_booth_id": 1, "in_booth_fraction_correct": 0.0,
             "professional_fraction_correct": 0.5, "asr_fraction_correct": 0.2},
            {"subject_id": 1, "subject_username": "A1", "project": "quick", "snr": 5,
             "in_booth_id": 2, "in_booth_fraction_correct": 1.0,
             "professional_fraction_correct": 1.0, "asr_fraction_correct": 0.8},
            {"subject_id": 1, "subject_username": "A1", "project": "quick", "snr": 10,
             "in_booth_id": 3, "in_booth_fraction_correct": 0.8,
             "professional_fraction_correct": 0.9, "asr_fraction_correct": 0.7},
            {"subject_id": 2, "subject_username": "A2", "project": "quick", "snr": 5,
             "in_booth_id": 4, "in_booth_fraction_correct": 0.6,
             "professional_fraction_correct": float("nan"), "asr_fraction_correct": 0.4},
            {"subject_id": 2, "subject_username": "A2", "project": "win", "snr": 5,
             "in_booth_id": 5, "in_booth_fraction_correct": 0.3,
             "professional_fraction_correct": 0.3, "asr_fraction_correct": 0.3},
            {"subject_id": 2, "subject_username": "A2", "project": "quick", "snr": float("nan"),
             "in_booth_id": 6, "in_booth_fraction_correct": 0.1,
             "professional_fraction_correct": 0.1, "asr_fraction_correct": 0.1},
        ])
        subject_snr, _ = sa.summarize_subject_snr(dataframe)
        path = os.path.join(self.create_tempdir().full_path, "quick.png")
        with mock.patch.object(sa.plt, "close") as close:
            sa.create_subject_snr_comparison_plot(subject_snr, "quick", path)
        figure = close.call_args.args[0]
        self.addCleanup(sa.plt.close, figure)
        self.assertTrue(os.path.getsize(path) > 0)
        self.assertEqual(tuple(figure.get_size_inches()), (10.0, 3.0))
        axes = figure.axes
        self.assertEqual(len(axes), 3)
        offsets = [axis.collections[0].get_offsets().tolist() for axis in axes]
        self.assertEqual(offsets, [
            [[0.5, 0.5], [0.7, 0.8], [0.4, 0.6]],
            [[0.5, 0.75], [0.8, 0.9]],
            [[0.5, 0.75], [0.7, 0.9]],
        ])
        colors = [axis.collections[0].get_facecolors() for axis in axes]
        self.assertTrue((colors[0][0] == colors[0][1]).all())
        self.assertTrue((colors[0][0] == colors[1][0]).all())
        self.assertTrue((colors[1][0] == colors[2][0]).all())
        self.assertFalse((colors[0][0] == colors[0][2]).all())
        self.assertEqual([text.get_text() for text in figure.legends[0].get_texts()], ["A1", "A2"])
        for axis in axes:
            fit_lines = [line for line in axis.lines if line.get_label().startswith("Linear fit:")]
            self.assertLen(fit_lines, 1)
            self.assertIn("y=", fit_lines[0].get_label())
            self.assertIn("R²=", fit_lines[0].get_label())
        first_fit = axes[0].lines[1]
        self.assertAlmostEqual(first_fit.get_ydata()[0], 0.5285714285714286)
        self.assertAlmostEqual(first_fit.get_ydata()[1], 0.7642857142857142)
        self.assertIn("y=0.79x+0.21", first_fit.get_label())

        with mock.patch.object(sa.plt, "close") as win_close:
            sa.create_subject_snr_comparison_plot(subject_snr, "win", path)
        win_figure = win_close.call_args.args[0]
        self.addCleanup(sa.plt.close, win_figure)
        for axis in win_figure.axes:
            self.assertEqual(axis.collections[0].get_offsets().tolist(), [[0.3, 0.3]])
            self.assertLen(axis.lines, 1)
            self.assertIn("Linear fit unavailable", [text.get_text() for text in axis.texts])

    def test_discrepancy_html_lists_differing_sources_and_asr_words(self):
        dataframe = pd.DataFrame(
            [
                {
                    "subject_username": "A1S1",
                    "in_booth_id": 10,
                    "test_utterance_id": 100,
                    "project": "quick",
                    "snr": 5,
                    "ground_truth": "<script>alert(1)</script>",
                    "reply_filename": 'uploads/speech & "test".wav',
                    "asr_words": ["dog", "near"],
                    "in_booth_fraction_correct": 0.5,
                    "asr_fraction_correct": 1.0,
                    "rater_pro1_fraction_correct": 0.5,
                    "rater_student_fraction_correct": 0.0,
                },
                {
                    "subject_username": "A1S1",
                    "in_booth_id": 11,
                    "test_utterance_id": 101,
                    "project": "quick",
                    "snr": 0,
                    "ground_truth": "red/bed",
                    "asr_words": ["red"],
                    "in_booth_fraction_correct": 1.0,
                    "asr_fraction_correct": 1.0,
                    "rater_pro1_fraction_correct": 1.0,
                    "rater_student_fraction_correct": 0.0,
                },
            ]
        )
        output_dir = os.path.join(self.create_tempdir().full_path, "reports", "quick")
        output_path = os.path.join(output_dir, "recognition_quick_discrepancies.html")

        count = sa.write_discrepancy_html(dataframe, ["pro1"], "quick", output_path)

        self.assertEqual(count, 1)
        self.assertTrue(os.path.isdir(output_dir))
        self.assertTrue(os.path.isfile(output_path))
        with open(output_path, encoding="utf-8") as file:
            page = file.read()
        self.assertIn("ASR recognized words", page)
        self.assertIn("Subject audio", page)
        self.assertIn('href="https://quicksin.stanford.edu/uploads/speech%20%26%20%22test%22.wav"', page)
        self.assertIn('<a class="recording-link"', page)
        self.assertIn('<dialog id="audio-dialog" aria-labelledby="audio-title">', page)
        self.assertIn('<audio id="audio-player" controls preload="metadata"></audio>', page)
        self.assertIn('audioDialog.showModal()', page)
        self.assertIn('audioPlayer.pause()', page)
        self.assertIn('audioPlayer.removeAttribute("src")', page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("dog near", page)
        self.assertIn("ASR fraction correct", page)
        self.assertIn("Professional rater: pro1", page)
        self.assertIn(
            "In-booth (0.500) vs ASR (1.000)<br>"
            "ASR (1.000) vs Professional: pro1 (0.500)",
            page,
        )
        self.assertNotIn("Professional rater: student", page)
        self.assertNotIn("<td>101</td>", page)

    def test_discrepancy_html_write_failure_reports_path(self):
        blocker = os.path.join(self.create_tempdir().full_path, "not_a_directory")
        with open(blocker, "w", encoding="utf-8") as file:
            file.write("file blocks directory creation")
        output_path = os.path.join(blocker, "recognition_quick_discrepancies.html")

        with self.assertRaisesRegex(OSError, output_path):
            sa.write_discrepancy_html(pd.DataFrame(), [], "quick", output_path)

    def test_score_uses_inline_alternatives_and_global_homonyms(self):
        homonyms = {"cat": {"kat"}, "kat": {"cat"}, "dog": {"puppy"}, "puppy": {"dog"}}
        matches = sa.score_asr_words(
            "cat/kitty dog",
            "quick",
            "en",
            ["kitty", "puppy"],
            homonyms,
        )
        self.assertEqual(matches, [True, True])

    def test_fetch_records_keeps_professional_raters_and_scores_each_source(self):
        db_path = os.path.join(self.create_tempdir().full_path, "summary.db")
        connection = sqlite3.connect(db_path)
        connection.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);
            CREATE TABLE audio_trials (
                id INTEGER PRIMARY KEY, project TEXT, lang TEXT, snr REAL,
                filename TEXT, answer TEXT
            );
            CREATE TABLE audio_results (
                id INTEGER PRIMARY KEY, subject INTEGER, trial INTEGER, reply_filename TEXT
            );
            CREATE TABLE audio_asr (ref INTEGER, data TEXT);
            CREATE TABLE audio_annotations (ref INTEGER, data TEXT);
            CREATE TABLE review_annotations (ref INTEGER, labeler INTEGER, data TEXT);
            INSERT INTO users VALUES (1, 'A1S1');
            INSERT INTO users VALUES (10, 'pro1@example.org');
            INSERT INTO users VALUES (11, 'pro2@example.org');
            INSERT INTO users VALUES (12, 'student@example.org');
            INSERT INTO audio_trials VALUES (20, 'quick', 'en', 5, 'test.wav', 'cat dog');
            INSERT INTO audio_results VALUES (30, 1, 20, 'sin_1_20');
            INSERT INTO audio_asr VALUES (30, '{"text":"cat puppy","model_name":"tiny.en"}');
            INSERT INTO audio_annotations VALUES (30, '[true, true]');
            INSERT INTO review_annotations VALUES (30, 10, '[true, false]');
            INSERT INTO review_annotations VALUES (30, 11, '[false, true]');
            INSERT INTO review_annotations VALUES (30, 12, '[true, true]');
            """
        )
        connection.commit()
        connection.close()

        records = sa.fetch_detail_records(
            db_path,
            {"pro1@example.org", "pro2@example.org"},
            {"dog": {"puppy"}, "puppy": {"dog"}},
        )
        detail = sa.build_detail_dataframe(records, {"pro1@example.org", "pro2@example.org"})

        self.assertEqual(len(detail), 1)
        row = detail.iloc[0]
        self.assertEqual(row["subject_id"], 1)
        self.assertEqual(row["test_utterance_id"], 20)
        self.assertEqual(row["in_booth_id"], 30)
        self.assertEqual(row["reply_filename"], "sin_1_20")
        self.assertEqual(json.loads(row["asr_words"]), ["cat", "puppy"])
        self.assertEqual(json.loads(row["in_booth_truth_values"]), [True, True])
        self.assertEqual(json.loads(row["asr_truth_values"]), [True, True])
        self.assertAlmostEqual(row["professional_fraction_correct"], 0.5)
        self.assertNotIn("student@example.org", row["professional_rater_truth_values"])

        snr_summary = sa.summarize_by_snr(detail)
        self.assertEqual(snr_summary.loc[0, "utterance_count"], 1)
        self.assertAlmostEqual(snr_summary.loc[0, "professional_fraction_correct"], 0.5)
        plot_path = os.path.join(self.create_tempdir().full_path, "comparison.png")
        sa.create_comparison_plot(detail, plot_path)
        self.assertTrue(os.path.getsize(plot_path) > 0)

    def test_recording_link_extension_and_unavailable(self):
        self.assertIn("/sin_1.wav", sa._recording_link("sin_1"))
        self.assertIn("/sin_1.wav", sa._recording_link("sin_1.wav"))
        self.assertIn("/sin_1.WAV", sa._recording_link("sin_1.WAV"))
        for value in (None, float("nan"), "", "uploads/", "FOREIGN123", "[invalid]", ".."):
            self.assertEqual(sa._recording_link(value), "Unavailable")

    def test_database_state_counts_missing_professional_rater_data(self):
        db_path = os.path.join(self.create_tempdir().full_path, "state.db")
        connection = sqlite3.connect(db_path)
        connection.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);
            CREATE TABLE audio_trials (
                id INTEGER PRIMARY KEY, project TEXT, lang TEXT
            );
            CREATE TABLE audio_results (
                id INTEGER PRIMARY KEY, subject INTEGER, trial INTEGER
            );
            CREATE TABLE audio_asr (ref INTEGER, data TEXT);
            CREATE TABLE audio_annotations (ref INTEGER, data TEXT);
            CREATE TABLE review_annotations (ref INTEGER, labeler INTEGER, data TEXT);
            INSERT INTO users VALUES (1, 'subject');
            INSERT INTO users VALUES (10, 'pro@example.org');
            INSERT INTO users VALUES (11, 'student@example.org');
            INSERT INTO audio_trials VALUES (20, 'quick', 'en');
            INSERT INTO audio_trials VALUES (21, 'quick', 'en');
            INSERT INTO audio_results VALUES (30, 1, 20);
            INSERT INTO audio_results VALUES (31, 1, 21);
            INSERT INTO audio_asr VALUES (30, '{"text":"cat"}');
            INSERT INTO audio_asr VALUES (31, '{"text":"dog"}');
            INSERT INTO audio_annotations VALUES (30, '[true]');
            INSERT INTO review_annotations VALUES (30, 10, '[true]');
            INSERT INTO review_annotations VALUES (30, 11, '[false]');
            """
        )
        connection.commit()
        connection.close()

        summary = sa.summarize_database_state(
            db_path,
            {"pro@example.org"},
            project="quick",
            language="en",
        )

        self.assertEqual(summary["result_utterances"], 2)
        self.assertEqual(summary["asr_utterances"], 2)
        self.assertEqual(summary["in_booth_utterances"], 1)
        self.assertEqual(summary["professional_rater_utterances"], 1)
        self.assertEqual(summary["missing_professional_rater_utterances"], 1)

    def test_subject_snr_summary_keeps_snr_lists_and_fits_srt(self):
        detail = pd.DataFrame(
            [
                {
                    "subject_id": 1,
                    "subject_username": "A1S1",
                    "project": "quick",
                    "snr": snr,
                    "in_booth_id": index,
                    "in_booth_fraction_correct": score,
                    "professional_fraction_correct": score,
                    "asr_fraction_correct": score,
                    "rater_pro1_fraction_correct": score,
                    "rater_pro2_fraction_correct": min(score + 0.1, 1.0),
                }
                for index, (snr, score) in enumerate([(-5, 0.1), (0, 0.5), (5, 0.9)], 1)
            ]
        )
        subject_snr, srts = sa.summarize_subject_snr(detail)

        self.assertEqual(subject_snr["snr"].tolist(), [-5, 0, 5])
        self.assertEqual(len(srts), 1)
        row = srts.iloc[0]
        self.assertEqual(json.loads(row["snrs"]), [-5.0, 0.0, 5.0])
        self.assertEqual(json.loads(row["asr_fractions_correct_by_snr"]), [0.1, 0.5, 0.9])
        self.assertTrue(math.isfinite(row["asr_srt"]))
        rater_srts = json.loads(row["professional_rater_srts"])
        valid_rater_srts = list(rater_srts.values())
        self.assertEqual(row["professional_srt"], sum(valid_rater_srts) / len(valid_rater_srts))
        self.assertAlmostEqual(
            row["professional_srt_std"],
            float(pd.Series(valid_rater_srts).std(ddof=1)),
        )
        self.assertTrue(math.isfinite(row["in_booth_srt"]))

        plot_path = os.path.join(self.create_tempdir().full_path, "srt_comparison.png")
        sa.create_srt_comparison_plot(srts, plot_path)
        self.assertTrue(os.path.getsize(plot_path) > 0)

    def test_srt_comparison_plot_labels_long_error_bars(self):
        srts = pd.DataFrame(
            {
                "subject_id": [1, 2, 3, 4, 5],
                "subject_username": ["A1S1", "A1S2", None, "A1S4", "A1S5"],
                "project": ["quick", "quick", "win", "win", "win"],
                "in_booth_srt": [2.0, 7.0, 6.0, 12.0, 9.0],
                "asr_srt": [2.5, 7.0, 6.5, 8.5, 9.5],
                "professional_srt": [3.0, 5.0, 7.0, 9.0, 10.0],
                "professional_srt_std": [2.0, 2.5, 8.0, 6.0, float("nan")],
            }
        )
        path = os.path.join(self.create_tempdir().full_path, "plot.png")
        for kwargs, expected in (({}, ["3", "A1S4"]), ({"label_error_bar_db": 3.0}, ["3", "A1S1", "A1S2", "A1S4"])):
            with self.subTest(kwargs=kwargs):
                with mock.patch.object(sa.plt, "close") as close:
                    sa.create_srt_comparison_plot(srts, path, **kwargs)
                    figure = close.call_args.args[0]
                    texts = [[text.get_text() for text in axis.texts] for axis in figure.axes]
                self.addCleanup(sa.plt.close, figure)
                self.assertEqual(sorted(texts[0]), expected)
                self.assertEqual(texts[1], [])
                self.assertEqual(sorted(texts[2]), expected)
                for axis in (figure.axes[0], figure.axes[2]):
                    colors = {
                        container.get_label(): container.lines[0].get_color()
                        for container in axis.containers
                    }
                    for annotation in axis.texts:
                        project = "win" if annotation.get_text() in {"3", "A1S4"} else "quick"
                        self.assertEqual(annotation.get_color(), colors[project])
                        username = annotation.get_text()
                        point = srts.iloc[2] if username == "3" else srts.loc[
                            srts["subject_username"] == username
                        ].iloc[0]
                        xcol, ycol = (
                            ("in_booth_srt", "professional_srt")
                            if axis is figure.axes[0]
                            else ("professional_srt", "asr_srt")
                        )
                        x, y, sd = point[xcol], point[ycol], point["professional_srt_std"]
                        expected_endpoint = (
                            (x, y + sd if y >= x else y - sd)
                            if ycol == "professional_srt"
                            else (x + sd if x >= y else x - sd, y)
                        )
                        self.assertEqual(annotation.xy, expected_endpoint)
                        self.assertBetween(annotation.xy[0], *axis.get_xlim())
                        self.assertBetween(annotation.xy[1], *axis.get_ylim())

    def test_srt_comparison_plot_adds_linear_regression(self):
        srts = pd.DataFrame(
            {
                "project": ["quick"] * 4,
                "in_booth_srt": [1.0, 2.0, 3.0, 4.0],
                "professional_srt": [2.0, 4.0, 6.0, 8.0],
                "asr_srt": [1.5, 3.5, 5.5, 7.5],
                "professional_srt_std": [float("nan")] * 4,
            }
        )
        path = os.path.join(self.create_tempdir().full_path, "plot.png")
        with mock.patch.object(sa.plt, "close") as close:
            sa.create_srt_comparison_plot(srts, path)
            figure = close.call_args.args[0]
        self.addCleanup(sa.plt.close, figure)

        for axis in figure.axes:
            fit_lines = [
                line
                for line in axis.lines
                if line.get_label().startswith("Linear fit:")
            ]
            self.assertLen(fit_lines, 1)
            self.assertEqual(fit_lines[0].get_linestyle(), ":")
            fit_label = fit_lines[0].get_label()
            self.assertIn("y=", fit_label)
            self.assertIn("R²=", fit_label)

    def test_srt_difference_histogram_labels_subjects_and_pooled_rater_sd(self):
        srts = pd.DataFrame(
            {
                "subject_id": [1, 2, 3, 4, 5],
                "subject_username": ["A1S1", "A1S2", "A1S3", None, "excluded"],
                "professional_srt": [10.0, 10.0, 10.0, 10.0, float("nan")],
                "professional_srt_count": [2, 2, 1, 0, 0],
                "professional_srt_std": [1.0, 1.0, float("nan"), float("nan"), float("nan")],
                "asr_srt": [10.0, 11.0, 12.0, 12.0, 14.0],
            }
        )
        figure, axis = sa.plt.subplots()
        self.addCleanup(sa.plt.close, figure)
        sa.plot_srt_difference_histogram(srts, "asr_srt", "ASR", axis, num_bins=2)

        self.assertEqual([patch.get_height() for patch in axis.patches[:2]], [1, 3])
        self.assertEqual([text.get_text() for text in axis.texts], ["A1S1", "A1S2", "A1S3", "4"])
        self.assertIn("n=4", axis.get_title())
        mean = 1.25
        sd = 1.0
        span = axis.patches[2]
        span_vertices = axis.transData.inverted().transform(span.get_transform().transform(span.get_path().vertices))
        self.assertAlmostEqual(span_vertices[:, 0].min(), mean - sd)
        self.assertAlmostEqual(span_vertices[:, 0].max(), mean + sd)
        self.assertAlmostEqual(axis.lines[0].get_xdata()[0], mean)
        self.assertIn(f"{sd:.2f} dB", axis.get_legend().get_texts()[0].get_text())
        self.assertEqual(
            axis.get_legend().get_title().get_text(),
            "Outliers outside mean +/- 1 rater SD: 1/4; Gaussian benchmark (matched SD): 1.27 (31.7%)",
        )

    def test_pooled_professional_srt_sd_uses_within_subject_degrees_of_freedom(self):
        srts = pd.DataFrame(
            {
                "professional_srt_count": [3, 2, 1, 0],
                "professional_srt_std": [1.0, math.sqrt(2.0), float("nan"), float("nan")],
            }
        )
        self.assertAlmostEqual(sa.pooled_professional_srt_sd(srts), math.sqrt(4.0 / 3.0))
        self.assertTrue(math.isnan(sa.pooled_professional_srt_sd(srts.iloc[2:])))
        self.assertEqual(
            sa.pooled_professional_srt_sd(pd.DataFrame(
                {"professional_srt_count": [2], "professional_srt_std": [0.0]}
            )),
            0.0,
        )

    def test_srt_difference_sd_summary_boundaries_and_small_samples(self):
        self.assertEqual(
            sa.format_srt_difference_sd_summary(pd.Series([-1.0, 0.0, 1.0]), 1.0),
            "Outliers outside mean +/- 1 rater SD: 0/3; Gaussian benchmark (matched SD): 0.95 (31.7%)",
        )
        self.assertEqual(
            sa.format_srt_difference_sd_summary(pd.Series([1.0, 1.0]), 0.0),
            "Outliers outside mean +/- 1 rater SD: 0/2; Gaussian benchmark not applicable (SD=0)",
        )
        self.assertEqual(
            sa.format_srt_difference_sd_summary(pd.Series([1.0]), float("nan")),
            "Outliers outside mean +/- 1 rater SD: not estimable (n=1)",
        )
        self.assertEqual(
            sa.format_srt_difference_sd_summary(pd.Series([], dtype=float), 1.0),
            "Outliers outside mean +/- 1 rater SD: not estimable (n=0)",
        )
        self.assertEqual(
            sa.format_srt_difference_sd_summary(pd.Series([1.0]), 1.0),
            "Outliers outside mean +/- 1 rater SD: 0/1; Gaussian benchmark (matched SD): 0.32 (31.7%)",
        )

    def test_print_srt_difference_sd_summaries_excludes_unpaired_subjects(self):
        srts = pd.DataFrame(
            {
                "project": ["quick"] * 4,
                "professional_srt": [0.0, 0.0, 0.0, float("nan")],
                "professional_srt_count": [2, 2, 2, 0],
                "professional_srt_std": [1.0, 1.0, 1.0, float("nan")],
                "in_booth_srt": [-1.0, 0.0, 1.0, 9.0],
                "asr_srt": [-2.0, 0.0, 1.0, 9.0],
            }
        )
        with mock.patch("builtins.print") as print_mock:
            sa.print_srt_difference_sd_summaries(srts)
        self.assertEqual(
            print_mock.call_args_list,
            [
                mock.call("Professional-rater pooled within-subject SD (quick): 1.00 dB"),
                mock.call("In-booth vs. Professional (quick): Outliers outside mean +/- 1 rater SD: 0/3; Gaussian benchmark (matched SD): 0.95 (31.7%)"),
                mock.call("ASR vs. Professional (quick): Outliers outside mean +/- 1 rater SD: 2/3; Gaussian benchmark (matched SD): 0.95 (31.7%)"),
            ],
        )

    def test_srt_difference_histogram_handles_single_and_missing_pairs(self):
        srts = pd.DataFrame(
            {
                "subject_id": [1, 2],
                "subject_username": ["A1S1", "A1S2"],
                "professional_srt": [1.0, float("nan")],
                "professional_srt_count": [1, 0],
                "professional_srt_std": [float("nan"), float("nan")],
                "in_booth_srt": [2.0, 3.0],
                "asr_srt": [float("nan"), 4.0],
            }
        )
        figure, axes = sa.plt.subplots(1, 2)
        self.addCleanup(sa.plt.close, figure)
        sa.plot_srt_difference_histogram(srts, "in_booth_srt", "In-booth", axes[0])
        sa.plot_srt_difference_histogram(srts, "asr_srt", "ASR", axes[1])
        self.assertIn("Pooled rater SD not estimable", [text.get_text() for text in axes[0].texts])
        self.assertIn("No valid data", [text.get_text() for text in axes[1].texts])

    def test_srt_difference_histogram_saves_separate_project_rows(self):
        srts = pd.DataFrame(
            {
                "subject_id": [1, 2],
                "subject_username": ["A1S1", "A1S2"],
                "project": ["quick", "win"],
                "professional_srt": [1.0, 2.0],
                "professional_srt_count": [2, 2],
                "professional_srt_std": [1.0, 2.0],
                "in_booth_srt": [2.0, 3.0],
                "asr_srt": [3.0, 4.0],
            }
        )
        path = os.path.join(self.create_tempdir().full_path, "histogram.png")
        with mock.patch.object(sa.plt, "close") as close:
            sa.create_srt_difference_histogram(srts, path, num_bins=2)
        figure = close.call_args.args[0]
        self.addCleanup(sa.plt.close, figure)
        self.assertGreater(os.path.getsize(path), 0)
        self.assertEqual(len(figure.axes), 4)
        self.assertIn("quick", figure.axes[0].get_title())
        self.assertIn("win", figure.axes[2].get_title())
        self.assertIn("1.00 dB", figure.axes[0].get_legend().get_texts()[0].get_text())
        self.assertIn("1.00 dB", figure.axes[1].get_legend().get_texts()[0].get_text())
        self.assertIn("2.00 dB", figure.axes[2].get_legend().get_texts()[0].get_text())
        self.assertIn("2.00 dB", figure.axes[3].get_legend().get_texts()[0].get_text())

    def test_fit_srt_recovers_logistic_midpoint(self):
        snrs = [-10, -5, 0, 5, 10, 15]
        expected_midpoint = 2.0
        scores = [1 / (1 + math.exp(-0.4 * (snr - expected_midpoint))) for snr in snrs]

        self.assertAlmostEqual(sa.fit_srt(snrs, scores), expected_midpoint, places=2)
        self.assertTrue(math.isnan(sa.fit_srt([0, 5], [0.2, 0.8]))) # Not enough points to fit reliably
        self.assertEqual(sa.fit_srt([0, 5, 10], [0.5, 0.5, 0.5]), 0.0)
        self.assertEqual(sa.fit_srt([10, 0, 5], [0.6, 0.8, 1.0]), 0.0)
        self.assertEqual(sa.fit_srt([10, 0, 5], [0.1, 0.2, 0.4]), 10.0)

    def test_fit_srt_clips_fitted_midpoints_to_finite_scored_snrs(self):
        snrs = [-100, 0, 5, 10, 15, 100]
        self.assertEqual(
            sa.fit_srt(snrs, [float("nan"), 0.3, 0.7, 0.9, 0.3, float("nan")]),
            0.0,
        )
        self.assertEqual(
            sa.fit_srt(snrs, [float("nan"), 0.1, 0.1, 0.5, 0.1, float("nan")]),
            15.0,
        )
        self.assertTrue(math.isnan(sa.fit_srt([0, 5], [float("nan"), float("nan")])))

    def test_bland_altman_statistics(self):
        reference = [1.0, 2.0, 3.0, 4.0]
        comparison = [1.2, 2.3, 3.4, 4.5]
        stats = sa.bland_altman_statistics(reference, comparison)
        differences = [0.2, 0.3, 0.4, 0.5]
        # Bias is the mean of comparison-reference; the SD is the sample SD
        # of those four differences, and the limits are bias +/- 1.96 SD.
        mean_difference = sum(differences) / len(differences)
        sd_difference = float(pd.Series(differences).std(ddof=1))
        self.assertEqual(stats["n"], 4)
        self.assertAlmostEqual(stats["mean_difference"], mean_difference)
        self.assertAlmostEqual(stats["sd_difference"], sd_difference)
        self.assertLess(stats["bias_ci_lower"], mean_difference)
        self.assertGreater(stats["bias_ci_upper"], mean_difference)
        self.assertLess(stats["bias_p_value"], 0.05)
        self.assertAlmostEqual(stats["loa_lower"], mean_difference - 1.96 * sd_difference)
        self.assertAlmostEqual(stats["loa_upper"], mean_difference + 1.96 * sd_difference)

    def test_icc_3_1_statistics(self):
        # Identical measures have no residual error, so ICC(3,1) is exactly 1.
        self.assertAlmostEqual(sa.icc_3_1([1.0, 2.0, 3.0, 4.0],
                                          [1.0, 2.0, 3.0, 4.0]),
                                          1.0)

        # The paired matrix is [[1, 1], [2, 3], [3, 2], [4, 4]]. Its subject
        # means are [1, 2.5, 2.5, 4] and its grand mean is 2.5. Thus
        # MS_subject = 2 * sum((subject_mean - 2.5)^2) / 3 = 3.
        # 
        # The factor of 2 is the number of measurements per subject (k=2): 
        # reference and comparison. In a two-way ANOVA, the between-subject 
        # sum of squares is
        #   SS_subject = k * sum((subject_mean - grand_mean)^2)
        # and MS_subject = SS_subject / (n−1). Here, k=2 because each subject
        # contributes two values. It is not the number of professional raters.
        #
        # MS_error is the residual mean square: how much each paired measurement
        # differs after accounting for subject averages and overall measure
        # averages. Here, the residual sum of squares is 1, divided by 3 
        # residual degrees of freedom, so MS_error = 1/3.
        #
        # The residuals are the two-way ANOVA residuals: what remains after 
        # accounting for each subject’s overall level and each measure’s 
        # overall level. For each cell:
        #   e_ij = x_ij - x̄_i⋅ - x̄_⋅j + x̄
        #
        # ICC(3,1) uses these to estimate consistency:
        #   ICC(3,1) = (MS_subject - MS_error) / (MS_subject + MS_error) 
        #            = (3 - 1/3) / (3 + 1/3) = 0.8.
        # Therefore F = 3 / (1/3) = 9.
        nontrivial_icc = sa.icc_3_1_statistics(
            [1.0, 2.0, 3.0, 4.0],
            [1.0, 3.0, 2.0, 4.0],
        )
        self.assertAlmostEqual(nontrivial_icc["icc_3_1"], 0.8)
        self.assertAlmostEqual(nontrivial_icc["icc_f_statistic"], 9.0)
        self.assertGreater(nontrivial_icc["icc_p_value"], 0.0)

    def test_summarize_srt_agreement_and_report(self):
        reference = [1.0, 2.0, 3.0, 4.0]
        comparison = [1.2, 2.3, 3.4, 4.5]
        agreement = sa.summarize_srt_agreement(
            pd.DataFrame(
                {
                    "project": ["quick"] * 4,
                    "professional_srt": reference,
                    "in_booth_srt": comparison,
                    "asr_srt": [1.2, 2.1, 2.9, 4.4],
                }
            )
        )
        self.assertEqual(agreement["comparison"].tolist(), ["in_booth", "asr"])
        self.assertEqual(agreement["n"].tolist(), [4, 4])
        self.assertTrue(agreement["icc_3_1"].map(math.isfinite).all())
        self.assertTrue(agreement["bias_p_value"].map(math.isfinite).all())
        self.assertTrue(agreement["icc_p_value"].map(math.isfinite).all())
        report = sa.format_srt_agreement_report(agreement)
        self.assertIn("Bland-Altman bias", report)
        self.assertIn("significant bias", report)
        self.assertIn("ICC(3,1)", report)
        self.assertIn("clinically acceptable agreement", report)

        report_path = os.path.join(self.create_tempdir().full_path, "agreement.txt")
        self.assertEqual(sa.write_srt_agreement_report(agreement, report_path), report)
        with open(report_path, encoding="utf-8") as report_file:
            self.assertEqual(report_file.read().strip(), report)

    def test_noninferiority_uses_leave_one_rater_out_human_error(self):
        # The paired endpoint is ASR absolute error minus mean human
        # leave-one-out error. Values near 1 dB are below the 2 dB margin;
        # values of 4 dB are above it and must not pass noninferiority.
        rows = []
        for index, (professional_srt, asr_offset) in enumerate(
            [(0.0, 1.0), (1.0, 1.1), (2.0, 0.9), (3.0, 1.2)],
            start=1,
        ):
            rows.append(
                {
                    "subject_id": index,
                    "project": "noninferior",
                    "professional_srt": professional_srt,
                    "professional_rater_srts": json.dumps(
                        {"rater_a": professional_srt - 1.0, "rater_b": professional_srt + 1.0}
                    ),
                    "asr_srt": professional_srt + asr_offset,
                }
            )
            rows.append(
                {
                    "subject_id": index,
                    "project": "not_noninferior",
                    "professional_srt": professional_srt,
                    "professional_rater_srts": json.dumps(
                        {"rater_a": professional_srt - 1.0, "rater_b": professional_srt + 1.0}
                    ),
                    "asr_srt": professional_srt + 5.0,
                }
            )

        results = sa.summarize_noninferiority(pd.DataFrame(rows), margin_db=2.0).set_index("project")
        self.assertTrue(bool(results.loc["noninferior", "noninferior"]))
        # The test passes only when the one-sided 95% upper confidence bound,
        # not merely the observed mean difference, is below the margin.
        self.assertLess(results.loc["noninferior", "one_sided_95ci_upper_db"], 2.0)
        self.assertLess(results.loc["noninferior", "one_sided_p_value"], 0.05)
        self.assertFalse(bool(results.loc["not_noninferior", "noninferior"]))
        self.assertGreaterEqual(results.loc["not_noninferior", "one_sided_95ci_upper_db"], 2.0)

        report = sa.format_srt_agreement_report(
            pd.DataFrame(),
            noninferiority_df=results.reset_index(),
            margin_db=2.0,
        )
        self.assertIn("prespecified margin is 2.000 dB", report)
        self.assertIn("ASR is noninferior under this margin", report)
        self.assertIn("noninferiority was not established", report)

if __name__ == "__main__":
    absltest.main()