"""Lean model context and one automatic wait on a per-minute quota. No live network."""
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from backend.app.services.llm import providers
from backend.app.services.llm.providers import CompatibleProvider, ProviderError
from backend.app.services.llm.prompts import build_messages
from backend.app.services.llm.production_context import compact_messages, lean_messages
from backend.app.services.menu import MenuService
from backend.app.services.meal_engine import create_meal
from backend.app.services.action_policy import policy_context

OK = {'choices': [{'message': {'content': '{"message":"ok","actions":[]}'}}]}


def rate_limited(seconds, quota='tokens per minute'):
    body = io.BytesIO(json.dumps({'error': {'message': quota}}).encode())
    return HTTPError('https://x', 429, 'Too Many Requests', {'retry-after': str(seconds)}, body)


def provider(transport, wait=60):
    return CompatibleProvider(api_key='k', model='m', base_url='https://example.test/v1',
                              transport=transport, rate_limit_wait=wait)


class QuotaWaitTests(unittest.TestCase):
    def run_with(self, replies, wait=60):
        calls, sleeps = [], []
        def transport(*args):
            calls.append(args)
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        with patch.object(providers.time, 'sleep', sleeps.append):
            try:
                return provider(transport, wait).complete([{'role': 'user', 'content': 'x'}]), calls, sleeps, None
            except ProviderError as exc:
                return None, calls, sleeps, exc

    def test_minute_quota_is_waited_out_once_then_succeeds(self):
        result, calls, sleeps, error = self.run_with([rate_limited(12), OK])
        self.assertIsNone(error)
        self.assertEqual(result, '{"message":"ok","actions":[]}')
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [13])

    def test_repeated_rate_limits_are_waited_out_within_the_total_budget(self):
        result, calls, sleeps, error = self.run_with([rate_limited(12), rate_limited(12), OK])
        self.assertIsNone(error)
        self.assertEqual((len(calls), sleeps), (3, [13, 13]))

    def test_rate_limit_beyond_the_total_budget_fails_without_waiting_more(self):
        _, calls, sleeps, error = self.run_with([rate_limited(30), rate_limited(30)])
        self.assertEqual(error.code, 'PROVIDER_RATE_LIMITED')
        self.assertEqual((len(calls), sleeps), (2, [31]))

    def test_daily_quota_and_too_long_waits_fail_immediately(self):
        for reply, wait in ((rate_limited(5, 'tokens per day'), 60), (rate_limited(90), 60), (rate_limited(5), 0)):
            _, calls, sleeps, error = self.run_with([reply], wait)
            self.assertEqual(error.code, 'PROVIDER_RATE_LIMITED')
            self.assertEqual((len(calls), sleeps), (1, []))

    def test_invalid_wait_setting_is_a_configuration_error(self):
        for bad in (-1, 121, float('nan'), '60'):
            with self.assertRaises(ProviderError):
                provider(lambda *a: OK, bad)


class LeanContextTests(unittest.TestCase):
    def messages(self):
        state = create_meal()
        return compact_messages(build_messages('v3', MenuService(), state, 'Ajoute du maïs.',
                                               policy=policy_context(state, None, 'composition')))

    def test_only_asset_column_and_id_enum_are_removed(self):
        compact = self.messages()
        lean = lean_messages(compact)
        self.assertEqual(lean[1:], compact[1:])
        full_prefix, full_raw = compact[0]['content'].rsplit('\n', 1)
        lean_prefix, lean_raw = lean[0]['content'].rsplit('\n', 1)
        self.assertEqual(lean_prefix, full_prefix)
        full, slim = json.loads(full_raw), json.loads(lean_raw)
        self.assertLess(len(lean_raw), len(full_raw) - 2000)
        # Every menu row keeps every field except the 3D asset path.
        f_items, s_items = full['MENU_CONTEXT']['items'], slim['MENU_CONTEXT']['items']
        index = f_items['columns'].index('asset')
        self.assertEqual(s_items['columns'], [c for c in f_items['columns'] if c != 'asset'])
        self.assertEqual(s_items['rows'], [r[:index] + r[index + 1:] for r in f_items['rows']])
        ids = {r[0] for r in s_items['rows']}
        self.assertEqual(ids, set(full['ACTION_SCHEMA']['$defs']['item_id']['enum']))
        self.assertNotIn('enum', slim['ACTION_SCHEMA']['$defs']['item_id'])
        for key in ('MEAL_STATE', 'ACTION_POLICY'):
            self.assertEqual(slim[key], full[key])
        self.assertEqual({k: v for k, v in slim['MENU_CONTEXT'].items() if k != 'items'},
                         {k: v for k, v in full['MENU_CONTEXT'].items() if k != 'items'})


class FocusTests(unittest.TestCase):
    def test_other_categories_are_shortened_but_every_product_stays_listed(self):
        menu, state = MenuService(), create_meal()
        state['active_category'] = 'plat'
        state['categories']['plat'] = {'type': 'plat', 'size': None,
                                       'slots': {s: [] for s in menu.category('plat')['slot_order']}}
        lean = lean_messages(compact_messages(build_messages(
            'v3', menu, state, 'Ajoute un steak', policy=policy_context(state, None, 'composition'))))
        context = json.loads(lean[0]['content'].rsplit('\n', 1)[1])
        items = context['MENU_CONTEXT']['items']
        rows = items['rows']
        self.assertEqual({r[0] for r in rows}, {i['id'] for i in menu.items()})
        for row in rows:
            if row[1] == 'plat':
                self.assertGreater(len(row), 5)
            else:
                self.assertEqual(len(row), 5)
        self.assertIn('never guess', items['encoding'])
        self.assertEqual(list(context)[:2], ['MENU_CONTEXT', 'ACTION_SCHEMA'])


if __name__ == '__main__':
    unittest.main()
