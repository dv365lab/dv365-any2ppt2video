import unittest

import ppt2video as p


class ContinuousSpeechAlignmentTests(unittest.TestCase):
    def assert_valid_cues(self, cues, display, duration):
        self.assertEqual(display, [cue[2] for cue in cues])
        for i, (start, end, _) in enumerate(cues):
            self.assertGreaterEqual(start, 0)
            self.assertGreater(end, start)
            self.assertLessEqual(end, duration)
            if i:
                self.assertGreaterEqual(start, cues[i - 1][1])

    def test_chinese_word_crossing_cue_boundary_uses_word_time(self):
        display = ['信号通过数', '据链路层处理。']
        words = [p.Word(.2, .6, '信号'), p.Word(.6, 1.2, '通过'),
                 p.Word(1.2, 2.4, '数据链路层'), p.Word(2.5, 2.9, '处理')]
        cues = p.align_cues(display, display, words, 3.4,
                            spoken_text='信号通过数据链路层处理。')
        self.assertAlmostEqual(.2, cues[0][0])
        self.assertAlmostEqual(1.44, cues[1][0])
        self.assertAlmostEqual(1.44, cues[0][1])
        self.assert_valid_cues(cues, display, 3.4)

    def test_word_can_span_three_cues_without_equal_segment_fallback(self):
        display = ['前数据', '链路', '层后']
        words = [p.Word(.1, .4, '前'), p.Word(.5, 3, '数据链路层'), p.Word(3.2, 3.6, '后')]
        cues = p.align_cues(display, display, words, 4, spoken_text='前数据链路层后')
        self.assertAlmostEqual(1.5, cues[1][0])
        self.assertAlmostEqual(2.5, cues[2][0])
        self.assert_valid_cues(cues, display, 4)

    def test_english_spaces_are_not_extra_cue_offsets(self):
        display = ['A data', 'link layer.']
        words = [p.Word(.1, .2, 'A'), p.Word(.3, .7, 'data'),
                 p.Word(.9, 1.1, 'link'), p.Word(1.15, 1.7, 'layer')]
        cues = p.align_cues(display, display, words, 2,
                            spoken_text='A data link layer.')
        self.assertAlmostEqual(.9, cues[1][0])
        self.assert_valid_cues(cues, display, 2)

    def test_spelled_acronym_word_whitespace_is_normalized(self):
        display = ['UVM 用于', '验证。']
        spoken = ['U V M 用于', '验证。']
        words = [p.Word(.1, .6, 'U\tV  M'), p.Word(.6, 1, '用于'), p.Word(1.2, 1.5, '验证')]
        cues = p.align_cues(display, spoken, words, 1.8,
                            spoken_text='U V M 用于验证。')
        self.assertAlmostEqual(.1, cues[0][0])
        self.assertAlmostEqual(1.2, cues[1][0])
        self.assert_valid_cues(cues, display, 1.8)

    def test_handwritten_whitespace_and_repeated_words_align_in_order(self):
        display = [' 信号\t信', '号\n 信号。 ']
        words = [p.Word(.2, .4, '信号'), p.Word(.6, 1.4, '信 号'), p.Word(1.7, 2, '信号')]
        cues = p.align_cues(display, display, words, 2.3,
                            spoken_text=' 信号\t信号\n 信号。 ')
        self.assertAlmostEqual(.2, cues[0][0])
        self.assertAlmostEqual(1, cues[1][0])
        self.assert_valid_cues(cues, display, 2.3)

    def test_already_speed_adjusted_word_times_are_used_without_rescaling(self):
        display = ['数据', '链路层']
        words = [p.Word(.22 / 1.1, 2.42 / 1.1, '数据链路层')]
        cues = p.align_cues(display, display, words, 2.75 / 1.1,
                            spoken_text='数据链路层')
        self.assertAlmostEqual(.2, cues[0][0])
        self.assertAlmostEqual(1, cues[1][0])
        self.assert_valid_cues(cues, display, 2.75 / 1.1)

    def test_missing_or_unmatched_word_times_use_existing_weighted_fallback(self):
        display = ['很长很长的第一句', '短句']
        expected = p.align_cues(display, display, None, 4)
        for words in (None, [], [p.Word(.1, 1, '无法匹配')]):
            with self.subTest(words=words):
                cues = p.align_cues(display, display, words, 4,
                                    spoken_text=''.join(display))
                self.assertEqual(expected, cues)
                self.assert_valid_cues(cues, display, 4)

    def test_cross_cue_pronunciation_replacement_uses_weighted_fallback(self):
        display = ['传输数据', '链路层。']
        spoken = ['传输数据', '链路层。']
        expected = p.align_cues(display, spoken, None, 3)
        words = [p.Word(.1, .5, '传输'), p.Word(.7, 2.5, '第二层')]
        cues = p.align_cues(display, spoken, words, 3,
                            spoken_text='传输第二层。')
        self.assertEqual(expected, cues)
        self.assert_valid_cues(cues, display, 3)

    def test_word_times_are_bounded_or_fall_back_when_nonmonotonic(self):
        display = ['前句', '后句']
        words = [p.Word(.1, .4, '前句'), p.Word(.7, 2, '后句')]
        cues = p.align_cues(display, display, words, 1, spoken_text='前句后句')
        self.assertAlmostEqual(.7, cues[1][0])
        self.assertEqual(1, cues[-1][1])
        self.assert_valid_cues(cues, display, 1)
        reversed_times = [p.Word(.7, .8, '前句'), p.Word(.1, .4, '后句')]
        cues = p.align_cues(display, display, reversed_times, 1, spoken_text='前句后句')
        self.assertEqual(p.align_cues(display, display, None, 1), cues)
        self.assert_valid_cues(cues, display, 1)


if __name__ == '__main__':
    unittest.main()
