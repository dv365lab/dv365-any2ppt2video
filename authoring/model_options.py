"""Shared model controls for document authoring and existing-PPT narration."""
import argparse
import os


def parse_notes_words(value: str) -> int | None:
    if value.strip().lower() == 'auto':
        return None
    try:
        count = int(value)
        if 60 <= count <= 3000:
            return count
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('讲稿字数应为 auto（按页内容自适应）或 60–3000 的整数')


def add_model_arguments(parser):
    parser.add_argument('--model-config', help='本项目大模型配置 JSON；缺省使用已保存配置')
    parser.add_argument('--provider', choices=('openai', 'any2video', 'azure_openai', 'anthropic', 'google', 'ollama'))
    parser.add_argument('--model')
    parser.add_argument('--base-url')
    parser.add_argument('--api-key-env', help='本次大模型密钥的环境变量名；不把密钥写入命令行')
    parser.add_argument('--responses', action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument('--json-mode', action=argparse.BooleanOptionalAction, default=None,
                        help='启用服务端 JSON 输出格式；服务不支持时可关闭')
    parser.add_argument('--model-timeout', type=float)
    parser.add_argument('--max-tokens', type=int)
    parser.add_argument('--temperature', type=float)
    parser.add_argument('--reasoning', action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument('--reasoning-effort', choices=('minimal', 'low', 'medium', 'high'))


def model_overrides(args, env=None):
    values = {target: getattr(args, source, None) for source, target in (
        ('provider', 'provider'), ('model', 'model'), ('base_url', 'base_url'),
        ('api_key_env', 'api_key_env'), ('responses', 'use_responses_api'), ('json_mode', 'json_mode'),
        ('model_timeout', 'timeout'), ('max_tokens', 'max_tokens'), ('temperature', 'temperature'),
        ('reasoning', 'enable_reasoning'), ('reasoning_effort', 'reasoning_effort'))}
    values = {key: value for key, value in values.items() if value is not None and value != ''}
    environment = os.environ if env is None else env
    if values.get('api_key_env'):
        key = environment.get(values['api_key_env'])
        if not key:
            raise ValueError(f"环境变量 {values['api_key_env']} 未设置")
        values['api_key'] = key
    return values
