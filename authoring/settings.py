"""Independent local model settings shared by materials and PPT authoring.

Only public model settings are stored in JSON. A user-entered key is protected
with Windows DPAPI for the current user, or referenced by an explicit environment
variable. This module never reads another project's settings or implicit keys.
"""
from __future__ import annotations

import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Mapping

from .llm import LLMClient, LLMConfig, LLMError

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / '.settings' / 'model.json'
_ENTROPY = b'dv365-any2ppt2video:model-settings:v1'
_FIELDS = {'provider', 'model', 'base_url', 'use_responses_api', 'enable_reasoning',
           'reasoning_effort', 'temperature', 'max_tokens', 'timeout', 'retries',
           'repair_retries', 'api_version', 'json_mode', 'api_key_env'}


def _config_path(config_path=None) -> Path:
    return Path(config_path or DEFAULT_CONFIG_PATH).expanduser().resolve()


def _protect_key(value: str) -> str:
    if os.name != 'nt':
        raise LLMError('本系统不能使用 Windows DPAPI 保存密钥，请填写 api_key_env 并在环境变量中设置密钥')
    try:
        import win32crypt
        encrypted = win32crypt.CryptProtectData(value.encode('utf-8'), 'PPT authoring model key',
                                               _ENTROPY, None, None, 0)
        return base64.b64encode(encrypted).decode('ascii')
    except Exception:
        raise LLMError('无法使用 Windows DPAPI 保存密钥，请确认 pywin32 可用，或改用 api_key_env') from None


def _unprotect_key(value: str) -> str:
    if os.name != 'nt':
        raise LLMError('此密钥由 Windows DPAPI 保护，请在原 Windows 用户下使用，或重新设置密钥环境变量')
    try:
        import win32crypt
        encrypted = base64.b64decode(value, validate=True)
        _, raw = win32crypt.CryptUnprotectData(encrypted, _ENTROPY, None, None, 0)
        return raw.decode('utf-8')
    except Exception:
        raise LLMError('无法解密保存的密钥：请在原 Windows 用户下使用，或在大模型设置中重新填写 Key') from None


def _read_settings(config_path=None) -> tuple[Path, dict[str, Any], dict[str, str] | None]:
    path = _config_path(config_path)
    if not path.is_file():
        return path, {}, None
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        raise LLMError(f'无法读取本项目大模型配置，请检查 JSON 文件：{path}') from None
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('settings'), dict):
        raise LLMError('本项目大模型配置格式无效，请在大模型设置中重新保存')
    if data.get('api_key') or data['settings'].get('api_key'):
        raise LLMError('配置 JSON 不接受明文 API Key，请在大模型设置中加密保存或使用 api_key_env')
    public = {key: value for key, value in data['settings'].items() if key in _FIELDS}
    credential = data.get('credential')
    if credential is not None and (not isinstance(credential, dict) or credential.get('kind') != 'windows_dpapi'
                                    or not isinstance(credential.get('protected'), str)):
        raise LLMError('保存的密钥记录格式无效，请在大模型设置中重新填写 Key')
    return path, public, credential


def _environment_name(value: Any) -> str:
    name = str(value or '').strip()
    if name and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name):
        raise LLMError('api_key_env 必须是有效的环境变量名，不能直接填写密钥')
    return name


def load_public_settings(config_path=None) -> dict[str, Any]:
    """Safe GUI form values and status; never decrypt or return the saved key/blob."""
    path, public, credential = _read_settings(config_path)
    defaults = LLMConfig().public_config()
    values = {**defaults, 'api_key_env': '', **public}
    env_name = _environment_name(values.get('api_key_env'))
    storage = 'environment' if env_name else 'windows_dpapi' if credential else 'none'
    return {**values, 'configured': bool(str(public.get('model', '')).strip()),
            'has_api_key': bool(os.environ.get(env_name)) if env_name else bool(credential),
            'key_storage': storage, 'config_path': str(path)}


def load_model_config(overrides: Mapping[str, Any] | None = None, config_path=None) -> LLMConfig:
    """Resolve one active profile. Explicit call overrides never mutate the file."""
    _, saved, credential = _read_settings(config_path)
    changes = {key: value for key, value in dict(overrides or {}).items()
               if (key in _FIELDS or key == 'api_key') and value is not None}
    values = {**saved, **changes}
    if not str(values.get('model', '')).strip():
        raise LLMError('请先在“大模型设置”中填写接口、模型并保存，或提供本次 model 参数')
    explicit_key = str(changes.get('api_key', '')).strip()
    env_name = _environment_name(values.get('api_key_env'))
    if explicit_key:
        key = explicit_key
    elif env_name:
        key = os.environ.get(env_name, '')
        if not key:
            raise LLMError(f'密钥环境变量 {env_name} 未设置，请设置后重试或在大模型设置中填写 Key')
    elif credential:
        key = _unprotect_key(credential['protected'])
    else:
        key = ''
    # No inherited OPENAI_* or other project's environment silently changes this profile.
    values['api_key'] = key
    values['api_key_env'] = env_name
    return LLMConfig.from_mapping(values, env={})


def save_model_settings(values: Mapping[str, Any], api_key: str | None = None,
                        clear_key: bool = False, config_path=None) -> dict[str, Any]:
    """Save public settings atomically; blank password keeps the existing credential."""
    path, saved, credential = _read_settings(config_path)
    incoming = dict(values)
    if incoming.get('api_key'):
        raise LLMError('请通过 api_key 参数传入临时密钥，不要把它放进公开配置字典')
    merged = {**saved, **{key: value for key, value in incoming.items() if key in _FIELDS and value is not None}}
    if not str(merged.get('model', '')).strip():
        raise LLMError('请在“大模型设置”中填写模型名称后保存')
    env_name = _environment_name(merged.get('api_key_env'))
    new_key = str(api_key or '').strip()
    if clear_key and new_key:
        raise LLMError('不能同时填写新 Key 并选择清除 Key')
    # Validate all ordinary fields before encryption or changing any existing file.
    checked = LLMConfig.from_mapping({**merged, 'api_key_env': env_name}, env={})
    normalized = checked.public_config()
    normalized.update(retries=checked.retries, repair_retries=checked.repair_retries,
                      api_version=checked.api_version, api_key_env=env_name)
    if clear_key:
        credential = None
    elif new_key:
        credential = {'kind': 'windows_dpapi', 'protected': _protect_key(new_key)}
        normalized['api_key_env'] = ''  # A newly typed password wins over an older env selector.
    document = {'schema_version': 1, 'settings': normalized}
    if credential:
        document['credential'] = credential
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, prefix='.model-',
                                         suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        os.replace(temporary, path)
    except OSError:
        raise LLMError(f'无法保存本项目大模型配置，请检查目录权限：{path.parent}') from None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return load_public_settings(path)


def test_connection(config: LLMConfig) -> dict[str, Any]:
    """Exercise the configured generation API, not just a models-list endpoint."""
    started = time.monotonic()
    base = {'provider': config.provider, 'model': config.model}
    try:
        probe = replace(config, max_tokens=min(config.max_tokens, 2048), timeout=min(config.timeout, 90),
                        retries=0, repair_retries=0)
        def validate(data):
            if data.get('ok') is not True:
                raise ValueError('连接测试需要模型返回 {"ok":true}')
        LLMClient(probe).generate_json('这是大模型接口连接测试。只返回一个 JSON 对象。',
                                      '请返回 {"ok":true}，不添加其他内容。', validate)
        return {**base, 'ok': True, 'message': '模型响应正常，基础 JSON 生成测试通过；完整 PPT 内容仍需逐页校验。',
                'elapsed_seconds': round(time.monotonic() - started, 3)}
    except Exception as error:
        message = str(error)
        if config.api_key:
            message = message.replace(config.api_key, '[redacted]')
        return {**base, 'ok': False, 'message': message,
                'elapsed_seconds': round(time.monotonic() - started, 3)}
