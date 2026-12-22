import asyncio
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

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



class CodeBuddySettingsTests(unittest.TestCase):
    provider_id = 'builtin_codebuddy'
    catalog = [
        {'model': 'glm-5.3', 'name': 'GLM-5.3', 'vision': True, 'credits': ' 0.29x ',
         'efforts': [{'value': 'HIGH'}, {'value': 'high'}, {'value': 'unsupported'}, {'value': 'low'}]},
        {'model': 'hy4flash', 'name': 'Hy4 flash', 'vision': False, 'credits': '0.35x',
         'efforts': [{'value': 'medium'}, {'value': 'max'}]},
        {'model': 'hy4flash-free', 'name': 'Hy4 flash'},
        {'model': 'unnamed'},
    ]

    def setUp(self):
        import codex_reasoning
        from routes import settings

        self.addCleanup(config.refresh_custom_models)
        directory = Path(self.enterContext(TemporaryDirectory()))
        draft = {}
        self.enterContext(patch.object(config, 'SETTINGS', draft))
        self.enterContext(patch.object(settings, 'SETTINGS', draft))
        self.enterContext(patch.dict(config.CODEBUDDY_MODELS, clear=True))
        self.enterContext(patch.object(config, 'CODEBUDDY_MODELS_PATH', directory / 'codebuddy_models.json'))
        self.enterContext(patch.object(config, 'SETTINGS_PATH', directory / 'settings.json'))
        self.enterContext(patch.object(config, '_read_codex_catalog_models', return_value=[]))
        self.enterContext(patch.object(settings.antigravity_cli, 'catalog_due', return_value=False))
        self.enterContext(patch.object(codebuddy_cli, 'catalog_due', return_value=False))
        self.enterContext(patch.object(codex_reasoning, 'get_codex_reasoning_capabilities', return_value={}))
        config.refresh_custom_models()
        app = FastAPI()
        app.include_router(settings.router)
        self.client = self.enterContext(TestClient(app))

    def fetch_catalog(self):
        with patch.object(codebuddy_cli, 'probe_catalog', new_callable=AsyncMock, return_value=self.catalog) as probe:
            response = self.client.post('/api/providers/fetch-models', json={'provider_id': self.provider_id})
        probe.assert_awaited_once_with()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['error'], '')
        return response.json()['models']

    def save_selection(self, picked):
        response = self.client.put('/api/settings', json={'builtin_models': {self.provider_id: picked}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['ok'])

    def provider_models(self):
        return next(row['models'] for row in config.provider_registry() if row['id'] == self.provider_id)

    def character_models(self):
        response = self.client.get('/api/models')
        self.assertEqual(response.status_code, 200, response.text)
        return [row for row in response.json() if row['provider_id'] == self.provider_id]

    def test_strip_prompt_setting_defaults_and_round_trips(self):
        key = 'codebuddy_strip_prompt'

        def read_setting():
            response = self.client.get('/api/settings')
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()[key]

        self.assertIs(read_setting(), False)
        self.assertFalse(config.is_codebuddy_strip_prompt_enabled())
        for value, payload in ((True, {key: True}), (True, {}), (False, {key: False})):
            with self.subTest(payload=payload):
                response = self.client.put('/api/settings', json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIs(read_setting(), value)
                self.assertIs(config.is_codebuddy_strip_prompt_enabled(), value)
                self.assertIs(json.loads(config.SETTINGS_PATH.read_text(encoding='utf-8'))[key], value)

    def test_fetch_models_returns_ordered_normalized_metadata(self):
        rows = self.fetch_catalog()
        self.assertEqual(rows, [
            {'id': 'glm-5.3', 'key': 'CodeBuddy · GLM-5.3', 'label': 'GLM-5.3',
             'type': 'chat', 'owned_by': 'codebuddy', 'vision': True, 'credits': '0.29x',
             'thought_levels': ['high', 'low']},
            {'id': 'hy4flash', 'key': 'CodeBuddy · Hy4 Flash', 'label': 'Hy4 flash',
             'type': 'chat', 'owned_by': 'codebuddy', 'vision': False, 'credits': '0.35x',
             'thought_levels': ['medium', 'max']},
            {'id': 'hy4flash-free', 'key': 'CodeBuddy · Hy4 Flash Free', 'label': 'Hy4 flash',
             'type': 'chat', 'owned_by': 'codebuddy', 'vision': False, 'credits': '', 'thought_levels': []},
            {'id': 'unnamed', 'key': 'CodeBuddy · unnamed', 'label': 'CodeBuddy · unnamed',
             'type': 'chat', 'owned_by': 'codebuddy', 'vision': False, 'credits': '', 'thought_levels': []},
        ])
        self.assertEqual(config.CODEBUDDY_MODELS, {})
        self.assertEqual(self.provider_models(), [])
        self.assertEqual(self.character_models(), [])
        self.assertFalse(config.CODEBUDDY_MODELS_PATH.exists())
        self.assertFalse(config.SETTINGS_PATH.exists())

    def test_fetch_preview_preserves_existing_runtime_and_disk_catalog(self):
        cached = [{'model': 'cached-model', 'name': 'Cached Model'}]
        config.replace_codebuddy_models(cached, persist=True)
        before = config.CODEBUDDY_MODELS.copy()
        cached_bytes = config.CODEBUDDY_MODELS_PATH.read_bytes()
        with (
            patch.object(codebuddy_cli, '_catalog', cached),
            patch.object(codebuddy_cli, '_catalog_checked', 123),
            patch.object(codebuddy_cli, 'find_binary', return_value=['codebuddy']),
        ):
            self.assertEqual(len(self.fetch_catalog()), 4)
            self.assertIs(codebuddy_cli._catalog, cached)
            self.assertEqual(codebuddy_cli._catalog_checked, 123)
        self.assertEqual(config.CODEBUDDY_MODELS, before)
        self.assertEqual(config.CODEBUDDY_MODELS_PATH.read_bytes(), cached_bytes)
        self.assertEqual([row['model'] for row in self.provider_models()], ['cached-model'])
        self.assertEqual([row['model'] for row in self.character_models()], ['cached-model'])
        self.assertNotIn('builtin_models', config.SETTINGS)

    def test_saved_subset_reaches_registry_and_character_effort_selector(self):
        from codex_reasoning import supported_cli_efforts

        picked = [
            {**row, 'model': row['id']}
            for row in self.fetch_catalog()[:2]
        ]
        picked[1]['key'] = 'CodeBuddy · My Hy4'
        self.save_selection(picked)
        expected_keys = [row['key'] for row in picked]
        registry = self.provider_models()
        runtime = {key: row for key, row in config.MODELS.items() if row.get('provider_id') == self.provider_id}
        characters = self.character_models()
        persisted = config.load_settings()['builtin_models'][self.provider_id]
        self.assertEqual([row['key'] for row in persisted], expected_keys)
        self.assertEqual([row['key'] for row in registry], expected_keys)
        self.assertEqual(list(runtime), expected_keys)
        self.assertEqual([row['key'] for row in characters], expected_keys)
        for source, saved, provider_model, character in zip(picked, persisted, registry, characters, strict=True):
            key = source['key']
            for field in ('model', 'thought_levels', 'credits', 'vision'):
                self.assertEqual(saved[field], source[field], field)
                self.assertEqual(provider_model[field], source[field], field)
                self.assertEqual(runtime[key][field], source[field], field)
            self.assertEqual(character['credits'], source['credits'])
            self.assertEqual(character['vision'], source['vision'])
            self.assertEqual(character['reasoning_efforts'], source['thought_levels'])
            self.assertEqual(supported_cli_efforts(key), source['thought_levels'])

    def test_saved_empty_selection_survives_catalog_refresh(self):
        config.replace_codebuddy_models(self.catalog)
        self.assertNotIn(self.provider_id, config.normalize_builtin_models(config.SETTINGS.get('builtin_models')))
        self.assertEqual(len(self.provider_models()), 4)
        self.save_selection([])
        self.assertEqual(config.load_settings()['builtin_models'][self.provider_id], [])
        self.assertEqual(len(self.fetch_catalog()), 4)
        config.replace_codebuddy_models(self.catalog)
        self.assertEqual(self.provider_models(), [])
        self.assertEqual(self.character_models(), [])
        self.assertFalse(any(row.get('provider_id') == self.provider_id for row in config.MODELS.values()))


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

    def test_standard_command_has_explicit_tool_denials(self):
        command = codebuddy_cli.build_acp_command(['codebuddy'])
        self.assertEqual(command, codebuddy_cli.build_acp_command(['codebuddy'], strip_prompt=False))
        for flag in ('--acp', '--strict-mcp-config', '--no-session-persistence'):
            self.assertIn(flag, command)
        for flag in ('--tools', '--agent', '--agents', '--disallowedTools'):
            self.assertNotIn(flag, command)
        for flag, value in (('--permission-mode', 'dontAsk'), ('--setting-sources', 'none'),
                            ('--append-system-prompt', codebuddy_cli.COMPANION_PROMPT)):
            self.assertEqual(command[command.index(flag) + 1], value)
        settings = json.loads(command[command.index('--settings') + 1])
        self.assertEqual(settings['enableModelOptimization'], {'enabled': False})
        self.assertNotIn('allow', settings['permissions'])
        deny = set(settings['permissions']['deny'])
        self.assertEqual(len(deny), 92)
        self.assertTrue({'Read(**)', 'Bash(**)', 'ViewImage', 'SendMessage', 'Glob', 'Grep'} <= deny)
        self.assertNotIn('*', deny)

    def test_image_command_scopes_read_and_view_image(self):
        workspace = Path('isolated-codebuddy-test').resolve()
        home = workspace / 'cli-config'
        with patch.dict('os.environ', CODEBUDDY_CONFIG_DIR=str(home)):
            command = codebuddy_cli.build_acp_command(['codebuddy'], workspace=workspace, allow_view_image=True)
        settings = json.loads(command[command.index('--settings') + 1])['permissions']
        self.assertEqual(settings['allow'], [f'ViewImage({(home / "blobs").as_posix()}/**)'])
        deny = set(settings['deny'])
        self.assertTrue({
            f'Read({workspace.as_posix()}/**)', f'ViewImage({workspace.as_posix()}/**)',
            'Bash(**)', 'SendMessage', 'Glob', 'Grep',
        } <= deny)
        self.assertFalse({'Read(**)', 'ViewImage', '*'} & deny)

    def test_stripped_command_uses_custom_agent_and_full_tool_denials(self):
        binary = ['codebuddy']
        standard = codebuddy_cli.build_acp_command(binary)
        stripped = codebuddy_cli.build_acp_command(binary, strip_prompt=True, allow_view_image=True)
        self.assertEqual(stripped, codebuddy_cli.build_acp_command(binary, strip_prompt=True))
        self.assertEqual(stripped[:stripped.index('--tools')], standard[:standard.index('--append-system-prompt')])
        self.assertNotIn('--append-system-prompt', stripped)
        self.assertEqual(stripped[stripped.index('--tools'):], [
            '--tools', '', '--agent', 'codebuddy-companion', '--agents', codebuddy_cli.COMPANION_AGENTS,
        ])
        self.assertEqual(json.loads(stripped[-1]), {
            'codebuddy-companion': {
                'description': 'Personal companion replying in character.', 'prompt': codebuddy_cli.COMPANION_PROMPT,
            },
        })
        stripped_settings = json.loads(stripped[stripped.index('--settings') + 1])
        self.assertEqual(stripped_settings['enableModelOptimization'], {'enabled': False})
        permissions = stripped_settings['permissions']
        self.assertEqual(len(set(permissions['deny'])), 92)
        self.assertIn('ViewImage', permissions['deny'])
        self.assertNotIn('allow', permissions)

    async def test_image_profile_and_command_changes_replace_worker(self):
        binary = ['codebuddy']
        workspace = Path('isolated-codebuddy-test')
        original_command = codebuddy_cli.build_acp_command(binary, workspace=workspace)
        image_command = codebuddy_cli.build_acp_command(binary, workspace=workspace, allow_view_image=True)
        changed_command = [*image_command, '--disallowedTools', 'SendMessage']
        process = SimpleNamespace(returncode=None, stdout=asyncio.StreamReader(), stderr=None)
        with (
            patch.multiple(codebuddy_acp, _worker=None, _worker_loop=None),
            patch.object(codebuddy_acp._Session, 'initialize', new_callable=AsyncMock),
            patch.object(codebuddy_acp._Worker, 'close', new_callable=AsyncMock) as close,
            patch.object(codebuddy_cli, '_drain_stderr', new_callable=AsyncMock),
            patch.object(asyncio, 'create_subprocess_exec', return_value=process) as spawn,
        ):
            original, reused = await codebuddy_acp._acquire_worker(binary, workspace)
            self.assertFalse(reused)
            unchanged, reused = await codebuddy_acp._acquire_worker(binary, workspace)
            self.assertTrue(reused)
            self.assertIs(unchanged, original)
            image_worker, reused = await codebuddy_acp._acquire_worker(binary, workspace, allow_view_image=True)
            self.assertFalse(reused)
            self.assertNotEqual(original.profile_hash, image_worker.profile_hash)
            with patch.object(codebuddy_cli, 'build_acp_command', return_value=changed_command):
                replacement, reused = await codebuddy_acp._acquire_worker(binary, workspace, allow_view_image=True)
            self.assertFalse(reused)
            self.assertNotEqual(image_worker.profile_hash, replacement.profile_hash)
            stripped, reused = await codebuddy_acp._acquire_worker(binary, workspace, strip_prompt=True)
            self.assertFalse(reused)
            self.assertNotEqual(stripped.profile_hash, original.profile_hash)
            unchanged, reused = await codebuddy_acp._acquire_worker(binary, workspace, strip_prompt=True, allow_view_image=True)
            self.assertTrue(reused)
            self.assertIs(unchanged, stripped)
            standard_again, reused = await codebuddy_acp._acquire_worker(binary, workspace)
            self.assertFalse(reused)
            self.assertEqual(standard_again.profile_hash, original.profile_hash)
            self.assertEqual(close.await_count, 4)
            self.assertEqual([call.args for call in spawn.await_args_list], [
                tuple(original_command), tuple(image_command), tuple(changed_command),
                tuple(codebuddy_cli.build_acp_command(binary, strip_prompt=True, workspace=workspace)),
                tuple(original_command),
            ])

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

    def session_for(self, *messages, allow_view_image=False, strict_companion=False):
        stdout = asyncio.StreamReader()
        for message in messages:
            stdout.feed_data(json.dumps(message).encode() + b'\n')
        stdout.feed_eof()
        stdin = SimpleNamespace(write=Mock(), drain=AsyncMock())
        session = codebuddy_acp._Session(
            SimpleNamespace(stdin=stdin, stdout=stdout), initialized=True, allow_view_image=allow_view_image,
            strict_companion=strict_companion,
        )
        session.id = 's1'
        return session

    def update(self, kind, **update):
        return {'method': 'session/update', 'params': {'sessionId': 's1', 'update': {
            'sessionUpdate': kind, **update,
        }}}

    async def test_stripped_session_rejects_every_tool_event_immediately(self):
        for kind in ('tool_call', 'tool_call_update'):
            for status in (None, 'pending', 'in_progress', 'failed', 'completed'):
                with self.subTest(kind=kind, status=status):
                    fields = {'status': status, 'toolName': 'ViewImage'} if status else {}
                    session = self.session_for(self.update(kind, **fields), strict_companion=True)
                    with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '出现原生工具调用，已停止'):
                        await session.read()

    async def test_stripped_stream_retries_with_full_denial_on_image_turns(self):
        binary = ['codebuddy']
        workspace = Path('isolated-codebuddy-test')
        disconnected = self.session_for().process
        connected = self.session_for(
            {'id': 1, 'result': {'sessionId': 's1', 'configOptions': [{'id': 'model', 'currentValue': 'glm-5.3'}]}},
            self.update('tool_call_update', toolCallId='t1', status='failed', toolName='ViewImage'),
        ).process
        workers = [SimpleNamespace(process=process, next_id=0, supports_images=True)
                   for process in (disconnected, connected)]
        with (
            patch.object(codebuddy_cli, 'find_binary', return_value=binary),
            patch.object(codebuddy_cli, 'prepare_workspace', return_value=workspace),
            patch.object(codebuddy_acp, 'current_generation', return_value=object()),
            patch.object(codebuddy_acp, '_record_completion'),
            patch.object(codebuddy_acp, '_acquire_worker', side_effect=[(workers[0], True), (workers[1], False)]) as acquire,
            patch.object(codebuddy_acp, '_close_worker') as close,
            patch('system_logs.record_cli_prompt', new_callable=AsyncMock),
        ):
            with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '出现原生工具调用，已停止'):
                async for _ in codebuddy_acp.stream(
                    'describe the image', 'glm-5.3', workspace=workspace, strip_prompt=True,
                    inline_images=({'mimeType': 'image/png', 'data': 'aGVsbG8='},),
                ):
                    self.fail('the forbidden tool update must not escape as stream activity')
        self.assertEqual(acquire.await_args_list, [call(binary, workspace, allow_view_image=False, strip_prompt=True)] * 2)
        self.assertEqual(close.await_count, 2)

    async def test_denied_tool_attempts_recover_to_end_turn(self):
        for name in ('Read', 'ViewImage'):
            with self.subTest(name=name):
                session = self.session_for(
                    self.update('tool_call', status='in_progress', toolCallId='t1',
                                _meta={'codebuddy.ai/toolName': name}),
                    self.update('tool_call_update', toolCallId='t1', rawInput={'image_path': 'C:/partial'}),
                    self.update('tool_call', status='pending', toolCallId='t1'),
                    self.update('tool_call_update', status='failed', toolCallId='t1', rawOutput={'text': 'denied'}),
                    self.update('agent_message_chunk', content={'type': 'text', 'text': '我在。'}),
                    {'id': 1, 'result': {'stopReason': 'end_turn'}},
                )
                events = [event async for event in session.reply('prompt', ())]
                self.assertEqual(events[-2:], [('text', '我在。'), ('usage', {})])

    async def test_unauthorized_completion_stops_immediately(self):
        for name in ('Bash', 'Read', 'ViewImage'):
            with self.subTest(name=name):
                session = self.session_for(
                    self.update('tool_call', toolCallId='t1', status='pending', title=name),
                    self.update('tool_call_update', toolCallId='t1', status='completed'),
                )
                await session.read()
                with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, f'（{name}）'):
                    await session.read()

    async def test_statusless_image_path_mutation_invalidates_previous_path(self):
        with TemporaryDirectory() as directory, patch.dict('os.environ', CODEBUDDY_CONFIG_DIR=directory):
            root = codebuddy_cli.blob_dir()
            root.mkdir()
            blob = root / 'image.png'
            blob.touch()
            outside = root.parent / 'outside.png'
            outside.touch()
            for initially_known in (True, False):
                with self.subTest(initially_known=initially_known):
                    name = {'_meta': {'codebuddy.ai/toolName': 'ViewImage'}}
                    session = self.session_for(
                        self.update('tool_call', toolCallId='t1', status='pending',
                                    rawInput={'image_path': str(blob)}, **(name if initially_known else {})),
                        self.update('tool_call_update', toolCallId='t1', rawInput={'image_path': str(outside)},
                                    **({} if initially_known else name)),
                        self.update('tool_call_update', toolCallId='t1', status='completed'),
                        allow_view_image=True,
                    )
                    await session.read()
                    await session.read()
                    with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '（ViewImage）'):
                        await session.read()

    async def test_late_image_tool_name_rejects_cached_out_of_scope_path(self):
        with TemporaryDirectory() as directory, patch.dict('os.environ', CODEBUDDY_CONFIG_DIR=directory):
            codebuddy_cli.blob_dir().mkdir()
            outside = Path(directory) / 'outside.png'
            outside.touch()
            for initial_status, name_status in (('pending', None), (None, 'completed')):
                with self.subTest(initial_status=initial_status, name_status=name_status):
                    session = self.session_for(
                        self.update('tool_call_update', toolCallId='t1', status=initial_status,
                                    rawInput={'image_path': str(outside)}),
                        self.update('tool_call_update', toolCallId='t1', status=name_status,
                                    _meta={'codebuddy.ai/toolName': 'ViewImage'}),
                        allow_view_image=True,
                    )
                    await session.read()
                    with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '中继目录'):
                        await session.read()

    async def test_late_image_tool_name_accepts_cached_blob_path_at_completion(self):
        with TemporaryDirectory() as directory, patch.dict('os.environ', CODEBUDDY_CONFIG_DIR=directory):
            root = codebuddy_cli.blob_dir()
            root.mkdir()
            blob = root / 'image.png'
            blob.touch()
            session = self.session_for(
                self.update('tool_call_update', toolCallId='t1', rawInput={'image_path': str(blob)}),
                self.update('tool_call_update', toolCallId='t1', _meta={'codebuddy.ai/toolName': 'ViewImage'}),
                self.update('tool_call_update', toolCallId='t1', status='completed'),
                allow_view_image=True,
            )
            await session.read()
            await session.read()
            self.assertEqual((await session.read())['status'], 'completed')

    async def test_view_image_requires_valid_blob_path_before_completion(self):
        with TemporaryDirectory() as directory, patch.dict('os.environ', CODEBUDDY_CONFIG_DIR=directory):
            root = codebuddy_cli.blob_dir()
            root.mkdir()
            blob = root / 'image.png'
            blob.touch()
            outside = root.parent / 'outside.png'
            outside.touch()
            initial = self.update('tool_call', toolCallId='t1', status='in_progress', title='ViewImage')
            complete = self.update('tool_call_update', toolCallId='t1', status='completed')
            pending = self.update('tool_call', toolCallId='t1', status='pending', rawInput={'image_path': str(blob)})
            partial = self.update('tool_call_update', toolCallId='t1', rawInput={'image_path': str(blob)[:-5]})
            session = self.session_for(initial, partial, pending, complete, allow_view_image=True)
            for expected in ('in_progress', None, 'pending', 'completed'):
                self.assertEqual((await session.read()).get('status'), expected)
            session = self.session_for(initial, complete, allow_view_image=True)
            await session.read()
            with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, 'ViewImage'):
                await session.read()
            for path in (outside, root / '..' / 'outside.png', root / 'missing.png'):
                with self.subTest(path=path.name):
                    session = self.session_for(initial, self.update(
                        'tool_call', toolCallId='t1', status='pending', rawInput={'image_path': str(path)},
                    ), allow_view_image=True)
                    await session.read()
                    with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '中继目录'):
                        await session.read()

    async def test_view_image_rejects_filesystem_link_escape(self):
        with TemporaryDirectory() as directory, patch.dict('os.environ', CODEBUDDY_CONFIG_DIR=directory):
            root = codebuddy_cli.blob_dir()
            root.mkdir()
            outside = root.parent / 'outside'
            outside.mkdir()
            (outside / 'image.png').touch()
            link = root / 'alias'
            if os.name == 'nt':
                subprocess.run(
                    ['powershell.exe', '-NoProfile', '-Command',
                     '$ErrorActionPreference = "Stop"; New-Item -ItemType Junction '
                     '-Path $env:YYH_TEST_IMAGE_ALIAS -Target $env:YYH_TEST_IMAGE_TARGET | Out-Null'],
                    env={**os.environ, 'YYH_TEST_IMAGE_ALIAS': str(link), 'YYH_TEST_IMAGE_TARGET': str(outside)},
                    check=True, capture_output=True,
                )
            else:
                link.symlink_to(outside, target_is_directory=True)
            try:
                session = self.session_for(self.update(
                    'tool_call', toolCallId='t1', status='pending', title='ViewImage',
                    rawInput={'image_path': str(link / 'image.png')},
                ), allow_view_image=True)
                with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '中继目录'):
                    await session.read()
            finally:
                if os.name == 'nt':
                    link.rmdir()

    async def test_permission_request_is_cancelled_and_raises(self):
        for strict_companion in (False, True):
            with self.subTest(strict_companion=strict_companion):
                session = self.session_for(
                    {'id': 9, 'method': 'session/request_permission', 'params': {}}, strict_companion=strict_companion,
                )
                with self.assertRaisesRegex(codebuddy_cli.CodeBuddyError, '原生工具权限'):
                    await session.read()
                reply = json.loads(session.process.stdin.write.call_args.args[0])
                self.assertEqual(reply['result'], {'outcome': {'outcome': 'cancelled'}})

    async def test_provider_forwards_stream_and_usage(self):
        import ai_providers

        seen = {}

        async def fake_stream(prompt, model, image_paths=(), *, thought_level='', timeout=600, strip_prompt=False):
            seen.update(prompt=prompt, model=model, images=image_paths, thought_level=thought_level, timeout=timeout,
                        strip_prompt=strip_prompt)
            yield 'thought', '想一想'
            yield 'text', '你好'
            yield 'usage', {
                'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12,
                'cached_input_tokens': 0, 'reasoning_output_tokens': 1,
            }

        meta = {}
        with patch.object(ai_providers.codebuddy_acp, 'stream', fake_stream), patch.object(
            config, 'SETTINGS', {'codebuddy_strip_prompt': True},
        ):
            chunks = [chunk async for chunk in ai_providers.call_codebuddy_acp(
                [{'role': 'user', 'content': '你好'}], 'deepseek-v4.1-flash', meta,
                thought_level='high',
            )]
        text = ''.join(chunk for chunk in chunks if isinstance(chunk, str) and not chunk.startswith(ai_providers.CLI_STATUS_PREFIX))
        self.assertEqual(text, '你好')
        self.assertEqual(seen['model'], 'deepseek-v4.1-flash')
        self.assertEqual(seen['thought_level'], 'high')
        self.assertIs(seen['strip_prompt'], True)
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

            async def fake_stream(prompt, model, image_paths=(), *, thought_level='', timeout=600, strip_prompt):
                seen['thought_level'] = thought_level
                seen['strip_prompt'] = strip_prompt
                yield 'text', '好'

            meta = {}
            with patch('chatroom.load_chatroom_config', return_value=cfg), patch.object(
                ai_providers.codebuddy_acp, 'stream', fake_stream
            ), patch.object(config, 'SETTINGS', {}):
                with codex_reasoning.codex_actor('aion'):
                    chunks = [chunk async for chunk in ai_providers.call_codebuddy_acp(
                        [{'role': 'user', 'content': '你好'}], 'deepseek-v4.1-flash', meta,
                    )]
            self.assertEqual(seen['thought_level'], 'max')
            self.assertIs(seen['strip_prompt'], False)
            self.assertEqual(meta['reasoning_effort'], 'max')
            self.assertIn('好', ''.join(c for c in chunks if isinstance(c, str)))
        finally:
            config.CODEBUDDY_MODELS.clear()
            config.CODEBUDDY_MODELS.update(before)
            config.refresh_custom_models()


if __name__ == '__main__':
    unittest.main()
