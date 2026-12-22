"""Persistent CodeBuddy ACP worker with priority serial scheduling; one active session at a time."""
import asyncio
import base64
import contextlib
import hashlib
import heapq
import json
import mimetypes
import time
from pathlib import Path

import codebuddy_cli as cb
from generation_control import current_generation, terminate_process_tree


IDLE_TIMEOUT = 30 * 60
MAX_WORKER_TURNS = 60
MAX_WORKER_AGE = 4 * 3600
BACKGROUND_COOLDOWN = 1.5
CANCEL_WAIT_TIMEOUT = 3.0


class _PriorityGate:
    """Serialize ACP turns while letting foreground chat/game turns jump ahead."""

    def __init__(self):
        self._loop = None
        self._busy = False
        self._waiters = []
        self._seq = 0

    def _sync_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._busy = False
            self._waiters.clear()
            self._seq = 0
        return loop

    async def acquire(self, priority):
        loop = self._sync_loop()
        if not self._busy:
            self._busy = True
            return
        self._seq += 1
        future = loop.create_future()
        heapq.heappush(self._waiters, (priority, self._seq, future))
        try:
            await future
        except BaseException:
            if future.done() and not future.cancelled():
                self.release()
            raise

    def release(self):
        self._sync_loop()
        while self._waiters:
            _, _, future = heapq.heappop(self._waiters)
            if not future.done():
                future.set_result(None)
                return
        self._busy = False

    @contextlib.asynccontextmanager
    async def hold(self, priority):
        await self.acquire(priority)
        try:
            yield
        finally:
            self.release()


_gate = _PriorityGate()
_worker = None
_worker_loop = None
_last_completed_at = 0.0
_last_completed_loop = None


def _usage_int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _extract_usage(update):
    meta = update.get('_meta') if isinstance(update.get('_meta'), dict) else {}
    raw = meta.get('usage') if isinstance(meta.get('usage'), dict) else {}
    if not raw:
        wrapper = meta.get('codebuddy.ai/usage') if isinstance(meta.get('codebuddy.ai/usage'), dict) else {}
        raw = wrapper.get('usage') if isinstance(wrapper.get('usage'), dict) else {}
    if not raw:
        return None
    input_tokens = _usage_int(raw.get('prompt_tokens') or raw.get('inputTokens'))
    output_tokens = _usage_int(raw.get('completion_tokens') or raw.get('outputTokens'))
    total_tokens = _usage_int(raw.get('total_tokens') or raw.get('totalTokens')) or input_tokens + output_tokens
    prompt_details = raw.get('prompt_tokens_details') if isinstance(raw.get('prompt_tokens_details'), dict) else {}
    input_details = raw.get('inputTokensDetails') if isinstance(raw.get('inputTokensDetails'), dict) else {}
    completion_details = raw.get('completion_tokens_details') if isinstance(raw.get('completion_tokens_details'), dict) else {}
    output_details = raw.get('outputTokensDetails') if isinstance(raw.get('outputTokensDetails'), dict) else {}
    cached = _usage_int(
        raw.get('cached_tokens') or raw.get('cache_read_input_tokens')
        or prompt_details.get('cached_tokens') or input_details.get('cached_tokens')
    )
    reasoning = _usage_int(
        raw.get('completion_thinking_tokens')
        or completion_details.get('reasoning_tokens') or output_details.get('reasoning_tokens')
    )
    return {
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'total_tokens': total_tokens,
        'cached_input_tokens': cached,
        'reasoning_output_tokens': reasoning,
    }


def _tool_call_detail(update):
    if not isinstance(update, dict):
        return ''
    tool = update.get('toolCall') if isinstance(update.get('toolCall'), dict) else update
    name = str(tool.get('title') or tool.get('toolName') or tool.get('name') or '').strip()
    raw = tool.get('rawInput')
    if raw is None:
        raw = tool.get('input', tool.get('arguments'))
    if raw is not None:
        try:
            raw = json.dumps(raw, ensure_ascii=False)
        except (TypeError, ValueError):
            raw = str(raw)
        raw = str(raw)[:300]
    parts = [part for part in (name, raw) if part]
    return '：' + ' '.join(parts) if parts else ''


class _Session:
    def __init__(self, process, *, next_id=0, initialized=False, supports_images=False,
                 allow_view_image=False, strict_companion=False):
        self.process = process
        self.id = None
        self.next_id = next_id
        self.initialized = initialized
        self.supports_images = supports_images
        self.allow_view_image = allow_view_image
        self.strict_companion = strict_companion
        self.tool_names = {}
        self.validated_images = {}
        self.pending_image_inputs = {}
        self.active_prompt_id = None
        self.prompt_done = False
        self.cancelled = False
        self.last_usage = None

    async def write(self, fields):
        self.process.stdin.write((json.dumps({'jsonrpc': '2.0', **fields}, ensure_ascii=False) + '\n').encode('utf-8'))
        await self.process.stdin.drain()

    async def send_request(self, method, params):
        self.next_id += 1
        await self.write({'id': self.next_id, 'method': method, 'params': params})
        return self.next_id

    async def read(self):
        line = await self.process.stdout.readline()
        if not line:
            raise cb.CodeBuddyError('CodeBuddy ACP 连接已关闭，请检查 codebuddy 版本和登录状态')
        try:
            message = json.loads(line)
        except ValueError as exc:
            raise cb.CodeBuddyError('CodeBuddy ACP 输出不是有效 JSON，请检查 codebuddy 版本') from exc
        method = message.get('method')
        if method and 'id' in message:
            if method == 'session/request_permission':
                await self.write({'id': message['id'], 'result': {'outcome': {'outcome': 'cancelled'}}})
                raise cb.CodeBuddyError('CodeBuddy 陪伴模式请求原生工具权限，已停止' + _tool_call_detail(message.get('params') or {}))
            await self.write({'id': message['id'], 'error': {'code': -32601, 'message': 'Unsupported method'}})
            return {}
        if method == 'session/update':
            params = message['params']
            update = params['update']
            kind = update.get('sessionUpdate')
            other_session = self.id is not None and params.get('sessionId') != self.id
            if kind in ('tool_call', 'tool_call_update') and (self.strict_companion or not other_session):
                self.check_tool_update(update)
            if self.id is None or other_session:
                return {}
            if kind == 'usage_update':
                usage = _extract_usage(update)
                if usage:
                    self.last_usage = usage
            return update
        if method:
            return {}
        if 'error' in message:
            raise cb.CodeBuddyError(str(message['error'].get('message') or 'CodeBuddy ACP 请求失败'))
        return message

    def check_tool_update(self, update):
        if self.strict_companion:
            raise cb.CodeBuddyError('CodeBuddy 陪伴模式出现原生工具调用，已停止' + _tool_call_detail(update))

        call_id = update.get('toolCallId')
        meta = update.get('_meta')
        meta = meta if isinstance(meta, dict) else {}
        name = meta.get('codebuddy.ai/toolName') or update.get('toolName') or update.get('name')
        status = update.get('status')
        raw_input = update.get('rawInput')
        has_image_path = isinstance(raw_input, dict) and 'image_path' in raw_input
        # Updates with no status and no completion marker can contain partial paths.
        is_checkable = status is not None or meta.get('codebuddy.ai/toolArgumentsComplete') is True
        if isinstance(call_id, str) and call_id:
            name = name or self.tool_names.get(call_id) or update.get('title')
            if isinstance(name, str) and name:
                self.tool_names[call_id] = name
            if has_image_path:
                if self.validated_images.get(call_id) != raw_input['image_path']:
                    self.validated_images.pop(call_id, None)
                if not name:
                    self.pending_image_inputs[call_id] = (raw_input, is_checkable)
        else:
            name = None

        if name == 'ViewImage' and self.allow_view_image:
            cached = self.pending_image_inputs.pop(call_id, None)
            if cached is not None:
                cached_input, cached_checkable = cached
                if cached_checkable or is_checkable:
                    self._validate_image_path(call_id, cached_input['image_path'])
                elif not has_image_path:
                    self.pending_image_inputs[call_id] = cached
            if has_image_path:
                image_path = raw_input['image_path']
                if is_checkable:
                    self._validate_image_path(call_id, image_path)
                elif cached is not None and self.validated_images.get(call_id) != image_path:
                    # The cached path predates the path carried by this update.
                    self.validated_images.pop(call_id, None)
            if status == 'completed' and call_id in self.validated_images and call_id not in self.pending_image_inputs:
                return

        if status not in (None, 'in_progress', 'pending', 'failed'):
            detail = f'（{name}）' if name else ''
            raise cb.CodeBuddyError('CodeBuddy 陪伴模式出现未经允许的原生工具调用结果，已停止' + detail)

    def _validate_image_path(self, call_id, image_path):
        if not cb.is_relayed_image_path(image_path):
            raise cb.CodeBuddyError('CodeBuddy ViewImage 附件路径超出中继目录或无效，已停止')
        self.validated_images[call_id] = image_path

    async def request(self, method, params):
        req_id = await self.send_request(method, params)
        while True:
            message = await self.read()
            if message.get('id') == req_id:
                return message['result']

    async def initialize(self):
        init = await self.request('initialize', {'protocolVersion': 1, 'clientCapabilities': {}})
        if init.get('protocolVersion') != 1:
            raise cb.CodeBuddyError('CodeBuddy ACP 协议版本不兼容')
        caps = init.get('agentCapabilities') or {}
        self.supports_images = bool((caps.get('promptCapabilities') or {}).get('image'))
        self.initialized = True
        return init

    async def configure(self, workspace, model, thought_level, has_images):
        if not self.initialized:
            await self.initialize()
        if has_images and not self.supports_images:
            raise cb.CodeBuddyError('当前 CodeBuddy ACP 服务不支持图片')
        new = await self.request('session/new', {'cwd': str(workspace), 'mcpServers': []})
        session_id = new.get('sessionId')
        if not session_id:
            raise cb.CodeBuddyError('CodeBuddy ACP 未返回会话 ID')
        self.id = session_id
        options = new.get('configOptions') or []

        async def select(option_id, desired, required=False):
            nonlocal options
            current = next((o.get('currentValue') for o in options if o.get('id') == option_id), None)
            if current == desired:
                return
            if current is None and not required:
                return
            response = await self.request('session/set_config_option', {
                'sessionId': self.id, 'configId': option_id, 'value': desired,
            })
            options = response.get('configOptions') or []

        await select('mode', 'dontAsk')
        await select('model', model, required=True)
        if thought_level:
            await select('thought_level', thought_level, required=True)
        selected = {option.get('id'): option.get('currentValue') for option in options}
        if selected.get('model') != model:
            raise cb.CodeBuddyError('CodeBuddy ACP 未确认所选模型')
        if thought_level and selected.get('thought_level') != thought_level:
            raise cb.CodeBuddyError('CodeBuddy ACP 未确认所选思考档位')
        if 'mode' in selected and selected.get('mode') != 'dontAsk':
            raise cb.CodeBuddyError('CodeBuddy ACP 未启用 dontAsk 权限模式')

    async def reply(self, prompt, image_paths, inline_images=()):
        blocks = [{'type': 'text', 'text': prompt}]
        for filename in image_paths:
            path = Path(filename)
            mime = mimetypes.guess_type(path.name)[0] or 'image/png'
            blocks.append({
                'type': 'image',
                'mimeType': mime,
                'data': base64.b64encode(path.read_bytes()).decode('ascii'),
            })
        for image in inline_images:
            if not isinstance(image, dict):
                continue
            mime = str(image.get('mimeType') or image.get('mime_type') or 'image/png')
            data = str(image.get('data') or '')
            if data:
                blocks.append({'type': 'image', 'mimeType': mime, 'data': data})
        self.last_usage = None
        self.tool_names.clear()
        self.validated_images.clear()
        self.pending_image_inputs.clear()
        self.active_prompt_id = await self.send_request('session/prompt', {'sessionId': self.id, 'prompt': blocks})
        self.prompt_done = False
        has_text = False
        while True:
            event = await self.read()
            if event.get('id') == self.active_prompt_id:
                self.prompt_done = True
                result = event.get('result') or {}
                if result.get('stopReason') != 'end_turn' or not has_text:
                    raise cb.CodeBuddyError(f"CodeBuddy ACP 回复未完成（{result.get('stopReason')}）")
                yield 'usage', self.last_usage or {}
                return
            kind = event.get('sessionUpdate')
            content = event.get('content')
            text = (
                content.get('text')
                if kind in ('agent_message_chunk', 'agent_thought_chunk')
                and isinstance(content, dict)
                and content.get('type') == 'text'
                else None
            )
            if text:
                if kind == 'agent_message_chunk':
                    has_text = True
                    yield 'text', text
                else:
                    yield 'thought', text
            else:
                yield 'activity', None

    async def cancel(self):
        if not self.id or self.prompt_done or self.active_prompt_id is None or self.process.returncode is not None:
            return False
        self.cancelled = True
        try:
            await self.write({'method': 'session/cancel', 'params': {'sessionId': self.id}})
            async with asyncio.timeout(CANCEL_WAIT_TIMEOUT):
                while True:
                    event = await self.read()
                    if event.get('id') == self.active_prompt_id:
                        self.prompt_done = True
                        return True
        except (cb.CodeBuddyError, TimeoutError, OSError, ValueError, KeyError, TypeError):
            return False


class _Worker:
    def __init__(self, binary, workspace, process, stderr_task, loop, profile_hash=''):
        self.binary = tuple(binary)
        self.workspace = workspace
        self.profile_hash = profile_hash
        self.process = process
        self.stderr_task = stderr_task
        self.loop = loop
        self.next_id = 0
        self.supports_images = False
        self.idle_handle = None
        self.idle_token = 0
        self.started_at = time.monotonic()
        self.turns = 0

    def matches(self, binary, workspace, profile_hash=''):
        return (
            self.binary == tuple(binary)
            and self.workspace == workspace
            and self.profile_hash == profile_hash
        )

    def needs_rotation(self):
        if MAX_WORKER_TURNS > 0 and self.turns >= MAX_WORKER_TURNS:
            return True
        if MAX_WORKER_AGE > 0 and (time.monotonic() - self.started_at) >= MAX_WORKER_AGE:
            return True
        return False

    def is_alive(self):
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        return (
            self.process.returncode is None
            and not self.process.stdout.at_eof()
            and self.loop is running_loop
            and not self.loop.is_closed()
        )

    def disarm_idle(self):
        self.idle_token += 1
        if self.idle_handle is not None:
            self.idle_handle.cancel()
            self.idle_handle = None

    def arm_idle(self):
        self.disarm_idle()
        if IDLE_TIMEOUT <= 0 or not self.is_alive():
            return
        token = self.idle_token
        self.idle_handle = self.loop.call_later(IDLE_TIMEOUT, _schedule_idle_close, self, token)

    async def close(self):
        self.disarm_idle()
        try:
            self.process.stdin.close()
        except Exception:
            pass
        await terminate_process_tree(self.process)
        if self.stderr_task is not None:
            if not self.stderr_task.done():
                self.stderr_task.cancel()
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is not None and self.stderr_task.get_loop() is running_loop:
                await asyncio.gather(self.stderr_task, return_exceptions=True)


def _schedule_idle_close(target, token):
    if _worker is target and target.idle_token == token:
        asyncio.create_task(_close_idle_worker(target, token))


async def _close_idle_worker(target, token):
    async with _gate.hold(1):
        if _worker is target and target.idle_token == token:
            await _close_worker()


async def _close_worker():
    global _worker, _worker_loop
    worker = _worker
    _worker = None
    _worker_loop = None
    if worker is not None:
        await worker.close()


async def _acquire_worker(binary, workspace, *, allow_view_image=False, strip_prompt=False):
    global _worker, _worker_loop
    allow_view_image = allow_view_image and not strip_prompt
    command = cb.build_acp_command(
        binary, allow_view_image=allow_view_image, workspace=workspace, strip_prompt=strip_prompt,
    )
    profile_hash = hashlib.sha256(json.dumps(command, ensure_ascii=False).encode('utf-8')).hexdigest()
    loop = asyncio.get_running_loop()
    if _worker is not None:
        if (
            _worker.matches(binary, workspace, profile_hash)
            and _worker.is_alive()
            and not _worker.needs_rotation()
        ):
            _worker.disarm_idle()
            return _worker, True
        await _close_worker()

    process = await asyncio.create_subprocess_exec(
        *command, cwd=str(workspace),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024, **cb._process_options(),
    )
    stderr_task = asyncio.create_task(cb._drain_stderr(process.stderr))
    worker = _Worker(binary, workspace, process, stderr_task, loop, profile_hash=profile_hash)
    try:
        init_session = _Session(process, allow_view_image=allow_view_image, strict_companion=strip_prompt)
        async with asyncio.timeout(45):
            await init_session.initialize()
        worker.next_id = init_session.next_id
        worker.supports_images = init_session.supports_images
    except TimeoutError as exc:
        await worker.close()
        raise cb.CodeBuddyError('CodeBuddy ACP 握手超时') from exc
    except (ValueError, KeyError, TypeError) as exc:
        await worker.close()
        raise cb.CodeBuddyError(f'CodeBuddy ACP 响应格式不符合预期（{type(exc).__name__}）') from exc
    except BaseException:
        await worker.close()
        raise
    _worker = worker
    _worker_loop = loop
    return worker, False


def _record_completion():
    global _last_completed_at, _last_completed_loop
    _last_completed_at = time.monotonic()
    _last_completed_loop = asyncio.get_running_loop()


async def shutdown():
    global _last_completed_at, _last_completed_loop
    if _worker is not None:
        if _worker.loop is asyncio.get_running_loop():
            async with _gate.hold(0):
                await _close_worker()
        else:
            await _close_worker()
    _last_completed_at = 0.0
    _last_completed_loop = None


async def stream(prompt, model, image_paths=(), *, thought_level='', timeout=600,
                 workspace=cb.CHAT_WORKSPACE, inline_images=(), strip_prompt=False):
    binary = cb.find_binary()
    if not binary:
        raise cb.CodeBuddyError('未找到 codebuddy CLI，请先安装 CodeBuddy Code')
    priority = 0 if current_generation() is not None else 1
    async with _gate.hold(priority):
        loop = asyncio.get_running_loop()
        if priority and _last_completed_at > 0 and _last_completed_loop is loop:
            delay = BACKGROUND_COOLDOWN - (time.monotonic() - _last_completed_at)
            if delay > 0:
                await asyncio.sleep(delay)
        workspace = cb.prepare_workspace(workspace)
        from system_logs import record_cli_prompt
        await record_cli_prompt(prompt, developer=cb.COMPANION_PROMPT, images=image_paths)
        has_images = bool(image_paths or inline_images)
        allow_view_image = has_images and not strip_prompt
        worker, reused = await _acquire_worker(
            binary, workspace, allow_view_image=allow_view_image, strip_prompt=strip_prompt,
        )
        session = _Session(
            worker.process, next_id=worker.next_id, initialized=True,
            supports_images=worker.supports_images, allow_view_image=allow_view_image, strict_companion=strip_prompt,
        )
        keep_worker = False
        try:
            async with asyncio.timeout(45):
                try:
                    await session.configure(workspace, model, thought_level, has_images)
                except (cb.CodeBuddyError, OSError) as exc:
                    if not (
                        reused
                        and session.id is None
                        and (isinstance(exc, OSError) or 'ACP 连接已关闭' in str(exc))
                    ):
                        raise
                    await _close_worker()
                    worker, _ = await _acquire_worker(
                        binary, workspace, allow_view_image=allow_view_image, strip_prompt=strip_prompt,
                    )
                    session = _Session(
                        worker.process, next_id=worker.next_id, initialized=True,
                        supports_images=worker.supports_images, allow_view_image=allow_view_image, strict_companion=strip_prompt,
                    )
                    await session.configure(workspace, model, thought_level, has_images)
            async with asyncio.timeout(timeout):
                async for event in session.reply(prompt, image_paths, inline_images):
                    yield event
            worker.next_id = session.next_id
            worker.turns += 1
            keep_worker = worker.is_alive() and not worker.needs_rotation()
        except (asyncio.CancelledError, GeneratorExit):
            if await session.cancel():
                worker.turns += 1
                keep_worker = worker.is_alive() and not worker.needs_rotation()
            raise
        except TimeoutError as exc:
            raise cb.CodeBuddyError('CodeBuddy ACP 握手或回复超时') from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise cb.CodeBuddyError(f'CodeBuddy ACP 响应格式不符合预期（{type(exc).__name__}）') from exc
        finally:
            _record_completion()
            if keep_worker:
                worker.arm_idle()
            else:
                await _close_worker()
