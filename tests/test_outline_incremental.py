"""Large outlines grow through local additions without regenerating verified pages."""
import copy
import unittest

from authoring.outline_incremental import is_incremental_outline, prepare_incremental_outline


def unit(number):
    return {'id': f'unit_{number:02}', 'title': f'概念 {number}',
            'objective': f'理解概念 {number}', 'facts': [f'事实 {number}'],
            'source_refs': [f'doc:s{number:04}']}


def content(item, suffix=''):
    return {'index': 1, 'title': item['title'] + suffix, 'layout': 'content',
            'slide_type': 'content', 'content_points': list(item['facts']),
            'source_refs': list(item['source_refs']), 'learning_unit_ids': [item['id']]}


def outline(units, pages=None):
    pages = copy.deepcopy(pages if pages is not None else [content(item) for item in units])
    for index, page in enumerate(pages, 1):
        page['index'] = index
    return {'title': '保留用户主题', 'learning_units': copy.deepcopy(units), 'slides': pages}


class IncrementalOutlineTests(unittest.TestCase):
    def test_37_old_units_plus_three_new_preserve_all_48_existing_pages(self):
        old = [unit(number) for number in range(1, 38)]
        pages = [content(item) for item in old]
        pages.extend(content(item, '补充示例') for item in old[:11])
        previous = outline(old, pages)
        ledger = old + [unit(number) for number in range(38, 41)]
        before = copy.deepcopy((previous, ledger))
        result = prepare_incremental_outline(previous, ledger)
        self.assertEqual(len(result['slides']), 48)
        self.assertEqual(result['slides'], previous['slides'])
        self.assertEqual(result['title'], previous['title'])
        self.assertEqual(result['learning_units'], ledger)
        covered = {page['learning_unit_ids'][0] for page in result['slides']}
        self.assertEqual({item['id'] for item in ledger} - covered,
                         {'unit_38', 'unit_39', 'unit_40'})
        self.assertEqual((previous, ledger), before)
        result['slides'][0]['content_points'].append('修改返回副本')
        result['learning_units'][0]['facts'].append('修改台账副本')
        self.assertEqual((previous, ledger), before)

    def test_every_changed_unit_field_invalidates_all_its_pages_only(self):
        old = [unit(1), unit(2)]
        pages = [content(old[0]), content(old[1]), content(old[1], '示例')]
        previous = outline(old, pages)
        for field, value in [('title', '新的标题'), ('objective', '更新教学目标'),
                             ('facts', ['更新后的事实']), ('source_refs', ['doc:s0003'])]:
            with self.subTest(field=field):
                ledger = copy.deepcopy(old)
                ledger[1][field] = value
                before = copy.deepcopy((previous, ledger))
                result = prepare_incremental_outline(previous, ledger)
                self.assertEqual(result['slides'], previous['slides'][:1])
                self.assertEqual(result['learning_units'], ledger)
                self.assertEqual((previous, ledger), before)

    def test_unit_that_only_gains_sources_keeps_its_pages_and_cites_the_new_source(self):
        old = [unit(1), unit(2)]
        pages = [content(old[0]), content(old[1]), content(old[1], '示例')]
        previous = outline(old, pages)
        ledger = copy.deepcopy(old)
        ledger[1]['source_refs'].append('doc:s0009')
        result = prepare_incremental_outline(previous, ledger)
        self.assertEqual(len(result['slides']), 3)
        self.assertEqual(result['slides'][0], previous['slides'][0])
        for page in result['slides'][1:]:
            self.assertEqual(page['source_refs'], ['doc:s0002', 'doc:s0009'])
        self.assertEqual(previous['slides'][1]['source_refs'], ['doc:s0002'])

    def test_noncontent_pages_and_unknown_fields_are_preserved_and_renumbered(self):
        old = [unit(1), unit(2)]
        pages = []
        for kind in ['title', 'agenda', 'transition', 'conclusion', 'thankyou']:
            pages.append({**content(old[1]), 'slide_type': kind, 'title': kind,
                          'custom_data': {'value': kind}})
        pages.insert(2, content(old[1]))
        pages.insert(3, {**content(old[0]), 'visual_kind': 'architecture',
                         'visual_goal': '保留结构', 'custom_data': {'value': '原样保留'}})
        previous = outline(old, pages)
        ledger = copy.deepcopy(old)
        ledger[1]['facts'] = ['更新事实']
        result = prepare_incremental_outline(previous, ledger)
        expected = outline(ledger, [page for page in pages
            if page['slide_type'] != 'content' or page['learning_unit_ids'] == ['unit_01']])
        self.assertEqual(result, expected)

    def test_malformed_multi_and_unknown_bindings_remain_for_coverage_repair(self):
        old = [unit(1), unit(2)]
        bindings = [None, [], 'unit_02', ['unit_01', 'unit_02'], ['unit_unknown'], [None], [{}]]
        pages = [{**content(old[1]), 'learning_unit_ids': refs} for refs in bindings]
        missing = content(old[0])
        del missing['learning_unit_ids']
        pages.append(missing)
        previous = outline(old, pages)
        ledger = copy.deepcopy(old)
        ledger[1]['facts'] = ['新事实']
        result = prepare_incremental_outline(previous, ledger)
        self.assertEqual(result['slides'], previous['slides'])

    def test_removed_old_unit_is_rejected_without_mutation(self):
        previous = outline([unit(1), unit(2)])
        before = copy.deepcopy(previous)
        with self.assertRaisesRegex(ValueError, 'unit_02'):
            prepare_incremental_outline(previous, [unit(1), unit(3)])
        self.assertEqual(previous, before)

    def test_unit_order_change_preserves_pages(self):
        old = [unit(1), unit(2)]
        previous = outline(old)
        result = prepare_incremental_outline(previous, list(reversed(old)))
        self.assertEqual(result['slides'], previous['slides'])
        self.assertEqual(result['learning_units'], list(reversed(old)))

    def test_duplicate_ledger_ids_are_rejected(self):
        previous = outline([unit(1)])
        with self.assertRaises(ValueError):
            prepare_incremental_outline(previous, [unit(1), unit(1)])

    def test_incremental_gate_starts_at_twelve_old_pages_or_current_units(self):
        units = [unit(number) for number in range(1, 14)]
        self.assertFalse(is_incremental_outline(outline(units[:11]), units[:11],
                                               detail='detailed', slide_count=None))
        self.assertTrue(is_incremental_outline(outline(units[:11]), units[:12],
                                              detail='detailed', slide_count=None))
        self.assertTrue(is_incremental_outline(outline(units[:1], [content(units[0]) for _ in range(12)]),
                                              units[:1], detail='detailed', slide_count=None))

    def test_incremental_gate_excludes_initial_fixed_and_compact_outlines(self):
        units = [unit(number) for number in range(1, 14)]
        previous = outline(units)
        self.assertFalse(is_incremental_outline(None, units, detail='detailed', slide_count=None))
        self.assertFalse(is_incremental_outline(previous, units, detail='compact', slide_count=None))
        self.assertFalse(is_incremental_outline(previous, units, detail='detailed', slide_count=13))

    def test_incremental_gate_requires_valid_previous_outline(self):
        units = [unit(number) for number in range(1, 14)]
        for bad in [{}, {'slides': []}, {'slides': [None] * 12},
                    {**outline(units), 'title': ''},
                    {**outline(units), 'learning_units': []}]:
            with self.subTest(previous=bad):
                self.assertFalse(is_incremental_outline(bad, units, detail='detailed', slide_count=None))


if __name__ == '__main__':
    unittest.main()
