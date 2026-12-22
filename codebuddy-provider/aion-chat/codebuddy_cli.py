"""CodeBuddy CLI discovery and ACP companion profiles."""

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path


CHAT_WORKSPACE = Path(__file__).parent / 'data' / 'codebuddy-workspace'
COMPANION_PROMPT = (
    'You are a personal assistant responding directly to the user. Follow the supplied '
    'persona, relationship, language, memories, and recent messages naturally. '
    'Use the provided text protocols when appropriate; the application handles execution '
    'and returns results. Reply directly in character without extra acknowledgements, '
    'status reports, or unrequested planning. Use ViewImage only when the CLI relays an '
    'image attachment and supplies its path. Never call any other tool or inspect other '
    'files. If a tool is unavailable or denied, continue the conversation in character '
    'without mentioning tool names, permissions, or internal diagnostics.'
)
COMPANION_AGENT = 'codebuddy-companion'
COMPANION_AGENTS = json.dumps({
    COMPANION_AGENT: {'description': 'Personal companion replying in character.', 'prompt': COMPANION_PROMPT},
}, ensure_ascii=False)

# CodeBuddy 2.191.3 built-in tool enum. Keep in sync with the standalone lounge.
# Read, Bash and ViewImage rules are set below because they use argument patterns.
_OTHER_BUILTIN_TOOLS = (
    'LS', 'Write', 'Edit', 'MultiEdit', 'NotebookRead', 'NotebookEdit', 'BashOutput', 'KillShell',
    'Glob', 'Grep', 'TodoWrite', 'SaveMemory', 'MemoryUpdate', 'MemoryRecall', 'WebFetch',
    'WebSearch', 'Agent', 'TaskOutput', 'TaskCreate', 'TaskGet', 'TaskUpdate', 'TaskList',
    'TaskStop', 'EnterPlanMode', 'ExitPlanMode', 'SlashCommand', 'Skill', 'AskUserQuestion',
    'AskUserForStructuredInput', 'LSP', 'StructuredOutput', 'ImageGen', 'ToolSearch', 'ImageEdit',
    'Artifact', 'ArtifactControl', 'LibraryUpload', 'TeamCreate', 'TeamDelete', 'SendMessage',
    'MessageColleague', 'SpeakInChannel', 'ChannelTasks', 'CreateChannel', 'CreateColleague',
    'ListColleagues', 'ManageChannel', 'DeleteColleague', 'ManageColleague', 'SendUserMessage',
    'EnterWorktree', 'LeaveWorktree', 'CronCreate', 'CronDelete', 'CronList', 'DeferExecuteTool',
    'WeChatReply', 'WeComReply', 'WeComChannel', 'PushNotification', 'DelegateTool', 'PowerShell',
    'SkillManage', 'Component', 'Mods', 'ComputerUse', 'ComputerProvider', 'RemoteHostContext',
    'RemoteHostAutomation', 'ListMcpResources', 'ReadMcpResource', 'WaitForMcpServers', 'Workflow',
    'VideoGen', 'AudioTranscribe', 'ReportFindings', 'Monitor', 'ListAgents', 'InspectSelf',
    'InterruptAgent', 'CreateGoal', 'GetGoal', 'UpdateGoal', 'Compact', 'REPL', 'A2AGetAgentCard',
    'A2ASendMessage', 'A2AGetTask', 'A2ACancelTask',
)
CATALOG_TTL = 6 * 3600
_CATALOG_RETRY = 300
_catalog = []
_catalog_checked = None  # Last attempt, successful or not.
_catalog_lock = asyncio.Lock()


class CodeBuddyError(RuntimeError):
    pass


def _node_candidates(launcher: Path):
    yield os.environ.get('NODE_BIN')
    yield shutil.which('node')
    yield str(launcher.parent / 'node.exe')
    yield str(launcher.parent.parent / 'node.exe')


def _resolve_command(launcher: str) -> list[str]:
    path = Path(launcher)
    suffix = path.suffix.lower()
    if suffix in ('.cmd', '.bat', '.ps1'):
        js = path.parent / 'node_modules' / '@tencent-ai' / 'codebuddy-code' / 'bin' / 'codebuddy'
        if js.is_file():
            node = next((candidate for candidate in _node_candidates(path) if candidate and Path(candidate).is_file()), None)
            if node:
                return [str(node), str(js)]
        if os.name == 'nt':
            return [os.environ.get('COMSPEC') or 'cmd.exe', '/d', '/s', '/c', str(path)]
    if suffix == '.js':
        node = next((candidate for candidate in _node_candidates(path) if candidate and Path(candidate).is_file()), None)
        if node:
            return [str(node), str(path)]
    return [str(path)]


def find_binary():
    """Return the command prefix that launches CodeBuddy CLI, or None."""
    override = (os.environ.get('CODEBUDDY_BIN') or '').strip()
    if override and Path(override).exists():
        return _resolve_command(override)
    for name in ('codebuddy', 'codebuddy.exe', 'codebuddy.cmd', 'cbc'):
        launcher = shutil.which(name)
        if launcher:
            return _resolve_command(launcher)
    return None


def process_env(**extra):
    return {
        **os.environ,
        'NO_COLOR': '1',
        'DISABLE_TELEMETRY': '1',
        'DISABLE_ERROR_REPORTING': '1',
        'DISABLE_AUTOUPDATER': '1',
        'CODEBUDDY_DISABLE_AUTO_MEMORY': '1',
        'CODEBUDDY_DISABLE_PARENT_MEMORY': '1',
        'CODEBUDDY_DISABLE_SHELL_SNAPSHOT': '1',
        'CODEBUDDY_DISABLE_CRON': '1',
        'CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS': '1',
        **extra,
    }


def _process_options(**env):
    options = {'env': process_env(**env)}
    if os.name == 'nt':
        options['creationflags'] = subprocess.CREATE_NO_WINDOW
    return options


def blob_dir():
    config_dir = (os.environ.get('CODEBUDDY_CONFIG_DIR') or '').strip()
    return (Path(config_dir) if config_dir else Path.home() / '.codebuddy') / 'blobs'


def is_relayed_image_path(image_path):
    if not isinstance(image_path, str) or not image_path:
        return False
    try:
        path = Path(image_path)
        if not path.is_absolute() or '..' in path.parts:
            return False
        root = blob_dir().resolve(strict=True)
        resolved = path.resolve(strict=True)
        return resolved.is_file() and root in resolved.parents
    except (OSError, ValueError, RuntimeError):
        return False


def build_acp_command(binary, *, companion=True, allow_view_image=False, workspace=CHAT_WORKSPACE, strip_prompt=False):
    deny = ['Bash(**)', *_OTHER_BUILTIN_TOOLS]
    permissions = {'deny': deny}
    if allow_view_image and not strip_prompt:
        cwd = Path(workspace).resolve().as_posix()
        deny.extend([f'Read({cwd}/**)', f'ViewImage({cwd}/**)'])
        permissions['allow'] = [f'ViewImage({blob_dir().absolute().as_posix()}/**)']
    else:
        deny.extend(['Read(**)', 'ViewImage'])
    command = [
        *binary, '--acp',
        '--permission-mode', 'dontAsk',
        '--strict-mcp-config', '--setting-sources', 'none', '--no-session-persistence',
        '--settings', json.dumps({'permissions': permissions, 'enableModelOptimization': {'enabled': False}}),
    ]
    if strip_prompt:
        command += ['--tools', '', '--agent', COMPANION_AGENT, '--agents', COMPANION_AGENTS]
    elif companion:
        command += ['--append-system-prompt', COMPANION_PROMPT]
    return command


def prepare_workspace(workspace=CHAT_WORKSPACE):
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace.resolve()


def _timeout_seconds(value):
    import re

    match = re.fullmatch(r'(\d+)(ms|s|m|h)?', str(value or ''))
    if not match:
        return 600
    return max(1, int(match[1]) * {'ms': .001, 's': 1, 'm': 60, 'h': 3600, None: 1}[match[2]])


async def _drain_stderr(reader, limit=8192):
    tail = b''
    while chunk := await reader.read(4096):
        tail = (tail + chunk)[-limit:]
    return tail.decode('utf-8', errors='replace').strip()


async def _write_json(process, fields):
    process.stdin.write((json.dumps({'jsonrpc': '2.0', **fields}, ensure_ascii=False) + '\n').encode('utf-8'))
    await process.stdin.drain()


async def _read_json(process):
    line = await process.stdout.readline()
    if not line:
        raise CodeBuddyError('CodeBuddy ACP 连接已关闭，请检查 codebuddy 版本和登录状态')
    try:
        message = json.loads(line)
    except ValueError as exc:
        raise CodeBuddyError('CodeBuddy ACP 输出不是有效 JSON，请检查 codebuddy 版本') from exc
    if not isinstance(message, dict):
        raise CodeBuddyError('CodeBuddy ACP 输出格式异常')
    return message


async def _answer_server_request(process, message):
    if message.get('method') == 'session/request_permission':
        fields = {'id': message['id'], 'result': {'outcome': {'outcome': 'cancelled'}}}
    else:
        fields = {'id': message['id'], 'error': {'code': -32601, 'message': 'Unsupported method'}}
    await _write_json(process, fields)


def _normalize_credits(value):
    """把 ACP 返回的 credits 文案（如 x0.29 credits）归一为 0.29x。"""
    match = re.search(r'(?<![0-9.])([0-9]+(?:\.[0-9]+)?)(?![0-9.])', str(value or ''))
    return f'{match.group(1)}x' if match else ''


def _parse_catalog(result):
    rows = []
    models = ((result.get('models') or {}).get('availableModels') or [])
    if not models:
        for option in result.get('configOptions') or []:
            if option.get('id') == 'model':
                models = option.get('options') or []
                break
    for item in models:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get('modelId') or item.get('value') or item.get('id') or '').strip()
        if not model_id:
            continue
        name = str(item.get('name') or item.get('label') or model_id).strip() or model_id
        meta = item.get('_meta') if isinstance(item.get('_meta'), dict) else {}
        efforts = []
        seen = set()
        for effort in meta.get('effortOptions') or []:
            if not isinstance(effort, dict):
                continue
            value = str(effort.get('value') or '').strip().lower()
            if not value or value in seen:
                continue
            seen.add(value)
            efforts.append({'value': value, 'name': str(effort.get('name') or value)})
        credits = _normalize_credits(meta.get('credits') or item.get('description'))
        rows.append({
            'model': model_id,
            'name': name,
            'vision': bool(meta.get('supportsImages', False)),
            'credits': credits,
            'efforts': efforts,
        })
    return list({row['model']: row for row in rows}.values())


async def probe_catalog(timeout=45):
    binary = find_binary()
    if not binary:
        raise CodeBuddyError('未找到 codebuddy CLI')
    workspace = prepare_workspace()
    process = await asyncio.create_subprocess_exec(
        *build_acp_command(binary), cwd=str(workspace),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024, **_process_options(),
    )
    stderr_task = asyncio.create_task(_drain_stderr(process.stderr))
    try:
        async with asyncio.timeout(timeout):
            await _write_json(process, {
                'id': 1, 'method': 'initialize',
                'params': {'protocolVersion': 1, 'clientCapabilities': {}},
            })
            while True:
                message = await _read_json(process)
                if message.get('method') and 'id' in message:
                    await _answer_server_request(process, message)
                    continue
                if message.get('id') != 1:
                    continue
                if 'error' in message:
                    raise CodeBuddyError(str(message['error'].get('message') or 'CodeBuddy ACP 握手失败'))
                init = message.get('result') or {}
                if init.get('protocolVersion') != 1:
                    raise CodeBuddyError('CodeBuddy ACP 协议版本不兼容')
                break
            await _write_json(process, {
                'id': 2, 'method': 'session/new',
                'params': {'cwd': str(workspace), 'mcpServers': []},
            })
            while True:
                message = await _read_json(process)
                if message.get('method') and 'id' in message:
                    await _answer_server_request(process, message)
                    continue
                if message.get('id') != 2:
                    continue
                if 'error' in message:
                    raise CodeBuddyError(str(message['error'].get('message') or 'CodeBuddy 会话创建失败'))
                rows = _parse_catalog(message.get('result') or {})
                if not rows:
                    raise CodeBuddyError('CodeBuddy 未返回可识别的模型列表，请先完成 CLI 登录')
                return rows
    except TimeoutError as exc:
        raise CodeBuddyError('CodeBuddy ACP 握手或模型目录读取超时') from exc
    finally:
        from generation_control import terminate_process_tree
        try:
            await terminate_process_tree(process)
        finally:
            if not stderr_task.done():
                stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)


def catalog_due():
    if _catalog_checked is None:
        return True
    return time.monotonic() - _catalog_checked >= (CATALOG_TTL if _catalog else _CATALOG_RETRY)


async def discover_models(force=False):
    global _catalog, _catalog_checked
    async with _catalog_lock:
        if not force and not catalog_due():
            return list(_catalog)
        if not find_binary():
            return []
        _catalog_checked = time.monotonic()
        rows = await probe_catalog()
        _catalog = rows
        return list(rows)
