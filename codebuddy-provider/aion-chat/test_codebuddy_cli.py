import asyncio
import json
import unittest
from unittest.mock import patch

import codebuddy_acp
import codebuddy_cli
import config


class CodeBuddyConfigTests(unittest.TestCase):
    def setUp(self):
        self._before = dict(config.CODEBUDDY_MODELS)
        self.addCleanup(self._restore)

    def _restore(self):
        config.CODEBUDDY_MODELS.clear()
        config.CODEBUDDY_MODELS.update(self._before)
        config.refresh_custom_models()

    def test_catalog_builds_one_entry_per_model_with_levels(self):
        catalog = [
            {'model': 'hy4std', 'name': 'Hy4', 'vision': True,
             'efforts': [{'value': 'high', 'name': 'High'}]},
            {'model': 'hy4flash-free', 'name': 'Hy4 flash', 'vision': True,
             'efforts': [{'value': 'high', 'name': 'High'}]},
            {'model': 'hy4flash', 'name': 'Hy4 flash', 'vision': True,
             'efforts': [{'value': 'high', 'name': 'High'}]},
            {'model': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash', 'vision': True,
             'credits': '0.11x',
             'efforts': [{'value': 'low', 'name': 'Low'}, {'value': 'high', 'name': 'High'}]},
        ]
        config.replace_codebuddy_models(catalog)
        keys = list(config.CODEBUDDY_MODELS)
        self.assertEqual(len(keys), 4)
        self.assertIn('CodeBuddy · DeepSeek-V4.1-Flash', keys)
        self.assertIn('CodeBuddy · Hy4', keys)
        self.assertIn('CodeBuddy · Hy4 Flash Free', keys)
        self.assertIn('CodeBuddy · Hy4 Flash', keys)
        entry = config.MODELS['CodeBuddy · DeepSeek-V4.1-Flash']
        self.assertEqual(entry['provider'], 'codebuddy_cli')
        self.assertEqual(entry['model'], 'deepseek-v4.1-flash')
        self.assertEqual(entry['thought_levels'], ['low', 'high'])
        self.assertEqual(entry['credits'], '0.11x')
        self.assertTrue(entry['vision'])
        provider = next(item for item in config.provider_registry() if item['id'] == 'builtin_codebuddy')
        self.assertEqual(provider['protocol'], 'codebuddy_cli')
        self.assertFalse(provider['requires_key'])
        self.assertEqual(len(provider['models']), 4)
        self.assertEqual(provider['models'][0]['thought_levels'], ['high'])
        credits_model = next(item for item in provider['models'] if item['model'] == 'deepseek-v4.1-flash')
        self.assertEqual(credits_model['credits'], '0.11x')

    def test_builtin_override_keeps_thought_levels(self):
        table = config.normalize_builtin_models({
            'builtin_codebuddy': [{
                'key': 'CodeBuddy · Saved', 'model': 'deepseek-v4.1-flash',
                'thought_levels': ['low', 'max'], 'credits': '0.29x', 'vision': True,
            }],
        })
        self.assertEqual(table['builtin_codebuddy'][0]['thought_levels'], ['low', 'max'])
        provider = next(item for item in config.BUILTIN_PROVIDERS if item['id'] == 'builtin_codebuddy')
        rows = config.builtin_model_source(provider, table)
        self.assertEqual(rows[0]['thought_levels'], ['low', 'max'])
        self.assertEqual(rows[0]['credits'], '0.29x')
        self.assertEqual(rows[0]['key'], 'CodeBuddy · Saved')

    def test_sentinel_uses_vision_codebuddy_with_low_default(self):
        config.replace_codebuddy_models([
            {'model': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash', 'vision': True,
             'efforts': [{'value': 'low'}, {'value': 'high'}, {'value': 'max'}]},
            {'model': 'hy4std', 'name': 'Hy4', 'vision': True, 'efforts': [{'value': 'high'}]},
            {'model': 'text-only', 'name': 'Text Only', 'vision': False, 'efforts': [{'value': 'low'}]},
        ])
        with patch.object(config, 'SETTINGS', {'sentinel_route': 'custom:CodeBuddy · DeepSeek-V4.1-Flash'}):
            scfg = config.get_sentinel_config()
        self.assertEqual(scfg['provider'], 'codebuddy_cli')
        self.assertEqual(scfg['model'], 'deepseek-v4.1-flash')
        self.assertEqual(scfg['thought_level'], 'low')
        self.assertTrue(scfg['ready'])
        with patch.object(config, 'SETTINGS', {'sentinel_route': 'custom:CodeBuddy · Hy4'}):
            self.assertEqual(config.get_sentinel_config()['thought_level'], 'high')
        with patch.object(config, 'SETTINGS', {'sentinel_route': 'custom:CodeBuddy · Text Only'}):
            self.assertFalse(config.get_sentinel_config()['ready'])

    def test_effort_is_selected_per_actor_and_model(self):
        import codex_reasoning
        config.replace_codebuddy_models([
            {'model': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash', 'vision': True,
             'efforts': [{'value': 'low'}, {'value': 'high'}, {'value': 'max'}]},
            {'model': 'hy4std', 'name': 'Hy4', 'vision': True, 'efforts': [{'value': 'high'}]},
        ])
        key = 'CodeBuddy · DeepSeek-V4.1-Flash'
        self.assertEqual(codex_reasoning.supported_cli_efforts(key), ['low', 'high', 'max'])
        cfg = {'aion_model': key}
        codex_reasoning.update_codex_effort(cfg, 'aion', 'high', key)
        with patch('chatroom.load_chatroom_config', return_value=cfg):
            with codex_reasoning.codex_actor('aion'):
                self.assertEqual(codex_reasoning.get_codex_reasoning_effort('deepseek-v4.1-flash'), 'high')
            with codex_reasoning.codex_actor('connor'):
                self.assertIsNone(codex_reasoning.get_codex_reasoning_effort('deepseek-v4.1-flash'))
        with self.assertRaises(ValueError):
            codex_reasoning.update_codex_effort(cfg, 'connor', 'max', 'CodeBuddy · Hy4')
        codex_reasoning.update_codex_effort(cfg, 'aion', 'default', key)
        self.assertEqual(cfg['aion_efforts'], {})



class CodeBuddyProtocolTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_catalog_reads_model_metadata(self):
        rows = codebuddy_cli._parse_catalog({
            'models': {'availableModels': [{
                'modelId': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash',
                '_meta': {'supportsImages': True, 'credits': 'x0.29 credits', 'effortOptions': [
                    {'value': 'low', 'name': 'Low'}, {'value': 'high', 'name': 'High'},
                ]},
            }]},
        })
        self.assertEqual(rows, [{
            'model': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash', 'vision': True,
            'credits': '0.29x',
            'efforts': [{'value': 'low', 'name': 'Low'}, {'value': 'high', 'name': 'High'}],
        }])

    def test_build_command_disables_tools_and_persistence(self):
        command = codebuddy_cli.build_acp_command(['codebuddy'])
        self.assertIn('--acp', command)
        self.assertIn('--permission-mode', command)
        self.assertEqual(command[command.index('--permission-mode') + 1], 'dontAsk')
        self.assertIn('--no-session-persistence', command)
        agent = json.loads(command[command.index('--agents') + 1])
        self.assertEqual(agent[codebuddy_cli.COMPANION_AGENT]['tools'], ['SendMessage'])
        settings = json.loads(command[command.index('--settings') + 1])
        self.assertEqual(settings['permissions']['deny'], ['*'])

    def test_extract_usage_supports_both_sdk_shapes(self):
        first = codebuddy_acp._extract_usage({
            'sessionUpdate': 'usage_update',
            '_meta': {'usage': {
                'inputTokens': 12, 'outputTokens': 4, 'totalTokens': 16,
                'outputTokensDetails': {'reasoning_tokens': 3},
            }},
        })
        self.assertEqual(first, {
            'input_tokens': 12, 'output_tokens': 4, 'total_tokens': 16,
            'cached_input_tokens': 0, 'reasoning_output_tokens': 3,
        })
        second = codebuddy_acp._extract_usage({
            'sessionUpdate': 'usage_update',
            '_meta': {'usage': {
                'prompt_tokens': 20, 'completion_tokens': 5, 'total_tokens': 25,
                'prompt_tokens_details': {'cached_tokens': 7},
                'completion_tokens_details': {'reasoning_tokens': 2},
            }},
        })
        self.assertEqual(second['input_tokens'], 20)
        self.assertEqual(second['cached_input_tokens'], 7)
        self.assertEqual(second['reasoning_output_tokens'], 2)

    async def test_session_rejects_tool_calls_and_permission_requests(self):
        class StdIn:
            def __init__(self):
                self.data = b''

            def write(self, chunk):
                self.data += chunk

            async def drain(self):
                pass

        class StdOut:
            def __init__(self, messages):
                self.lines = [json.dumps(message).encode() + b'\n' for message in messages]
                self.at_eof = lambda: not self.lines

            async def readline(self):
                return self.lines.pop(0) if self.lines else b''

        class Process:
            def __init__(self, messages):
                self.stdin = StdIn()
                self.stdout = StdOut(messages)
                self.returncode = None

        tool_call = {
            'jsonrpc': '2.0', 'method': 'session/update',
            'params': {'sessionId': 's1', 'update': {
                'sessionUpdate': 'tool_call', 'toolCallId': 't1', 'title': 'Bash',
            }},
        }
        process = Process([tool_call])
        session = codebuddy_acp._Session(process, initialized=True)
        session.id = 's1'
        with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '原生工具调用'):
            await session.read()

        permission = {
            'jsonrpc': '2.0', 'id': 9, 'method': 'session/request_permission', 'params': {},
        }
        process = Process([permission])
        session = codebuddy_acp._Session(process, initialized=True)
        session.id = 's1'
        with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '原生工具权限'):
            await session.read()
        reply = json.loads(process.stdin.data.decode())
        self.assertEqual(reply['result'], {'outcome': {'outcome': 'cancelled'}})

    async def test_provider_forwards_stream_and_usage(self):
        import ai_providers

        seen = {}

        async def fake_stream(prompt, model, image_paths=(), *, thought_level='', timeout=600, workspace=None):
            seen.update(prompt=prompt, model=model, images=image_paths, thought_level=thought_level, timeout=timeout)
            yield 'thought', '想一想'
            yield 'text', '你好'
            yield 'usage', {
                'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12,
                'cached_input_tokens': 0, 'reasoning_output_tokens': 1,
            }

        meta = {}
        with patch.object(ai_providers.codebuddy_acp, 'stream', fake_stream):
            chunks = [chunk async for chunk in ai_providers.call_codebuddy_acp(
                [{'role': 'user', 'content': '你好'}], 'deepseek-v4.1-flash', meta,
                thought_level='high',
            )]
        text = ''.join(chunk for chunk in chunks if isinstance(chunk, str) and not chunk.startswith(ai_providers.CLI_STATUS_PREFIX))
        self.assertEqual(text, '你好')
        self.assertEqual(seen['model'], 'deepseek-v4.1-flash')
        self.assertEqual(seen['thought_level'], 'high')
        self.assertIn('[User]\n你好', seen['prompt'])
        self.assertEqual(meta['reasoning_content'], '想一想')
        self.assertEqual(meta['prompt_tokens'], 10)
        self.assertEqual(meta['completion_tokens'], 2)
        self.assertEqual(meta['total_tokens'], 12)

    async def test_sentinel_forwards_inline_image_and_low_effort(self):
        import ai_providers

        seen = {}

        async def fake_stream(prompt, model, image_paths=(), *, thought_level='', timeout=600, workspace=None, inline_images=()):
            seen.update(model=model, thought_level=thought_level, timeout=timeout, images=inline_images)
            yield 'text', '图片描述'

        with patch.object(ai_providers.codebuddy_cli, 'find_binary', return_value=['codebuddy']), patch.object(
            ai_providers.codebuddy_acp, 'stream', fake_stream
        ):
            result = await ai_providers.call_codebuddy_sentinel(
                '描述这张图', model='deepseek-v4.1-flash', thought_level='low',
                image_b64='aGVsbG8=', mime_type='image/png', timeout=30,
            )
        self.assertEqual(result, '图片描述')
        self.assertEqual(seen['model'], 'deepseek-v4.1-flash')
        self.assertEqual(seen['thought_level'], 'low')
        self.assertEqual(seen['timeout'], 30)
        self.assertEqual(seen['images'], ({'mimeType': 'image/png', 'data': 'aGVsbG8='},))

    async def test_provider_uses_saved_actor_effort_without_explicit_override(self):
        import ai_providers
        import codex_reasoning

        before = dict(config.CODEBUDDY_MODELS)
        try:
            config.replace_codebuddy_models([
                {'model': 'deepseek-v4.1-flash', 'name': 'DeepSeek-V4.1-Flash', 'vision': True,
                 'efforts': [{'value': 'low'}, {'value': 'high'}, {'value': 'max'}]},
            ])
            key = 'CodeBuddy · DeepSeek-V4.1-Flash'
            cfg = {'aion_model': key}
            codex_reasoning.update_codex_effort(cfg, 'aion', 'max', key)
            seen = {}

            async def fake_stream(prompt, model, image_paths=(), *, thought_level='', timeout=600, workspace=None):
                seen['thought_level'] = thought_level
                yield 'text', '好'

            meta = {}
            with patch('chatroom.load_chatroom_config', return_value=cfg), patch.object(
                ai_providers.codebuddy_acp, 'stream', fake_stream
            ):
                with codex_reasoning.codex_actor('aion'):
                    chunks = [chunk async for chunk in ai_providers.call_codebuddy_acp(
                        [{'role': 'user', 'content': '你好'}], 'deepseek-v4.1-flash', meta,
                    )]
            self.assertEqual(seen['thought_level'], 'max')
            self.assertEqual(meta['reasoning_effort'], 'max')
            self.assertIn('好', ''.join(c for c in chunks if isinstance(c, str)))
        finally:
            config.CODEBUDDY_MODELS.clear()
            config.CODEBUDDY_MODELS.update(before)
            config.refresh_custom_models()


if __name__ == '__main__':
    unittest.main()
