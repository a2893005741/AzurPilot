"""离线验证 OpenCode Go 会话头与两个 OpenAI 客户端入口。"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from module.llm import analyze_exception, client_headers
from module.statistics.daily_summary import DailySummaryService


OPENCODE_BASE = 'https://opencode.ai/inference/go/openai/v1'
OTHER_BASE = 'https://example.invalid/v1'


class TestLlmProviderHeaders(unittest.TestCase):
    def test_only_official_https_hostname_gets_stable_session(self):
        current = client_headers(OPENCODE_BASE)
        legacy = client_headers('https://OpenCode.AI/zen/go/v1')
        self.assertEqual(current, legacy)
        self.assertEqual('azurpilot/1.0', current['User-Agent'])
        self.assertEqual(4, UUID(hex=current['x-opencode-session']).version)
        current['x-opencode-session'] = 'local mutation'
        self.assertEqual(legacy, client_headers(OPENCODE_BASE))

        for base in (
            OTHER_BASE, 'https://example.invalid/opencode.ai',
            'https://opencode.ai.example.invalid/v1', 'http://opencode.ai/v1',
            'https://[malformed', None,
        ):
            with self.subTest(base=base):
                self.assertEqual({}, client_headers(base))

    @patch('openai.OpenAI')
    def test_error_analysis_and_daily_summary_client_wiring(self, openai):
        service = object.__new__(DailySummaryService)
        result = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='测试结果'))],
        )
        openai.return_value.chat.completions.create.return_value = result
        for base in (OPENCODE_BASE, OTHER_BASE):
            with self.subTest(base=base):
                expected = client_headers(base)
                openai.reset_mock()
                config = SimpleNamespace(
                    Error_LlmAnalysis=True, Error_LlmApiKey='fake-key',
                    Error_LlmApiBase=base, Error_LlmModel='test-model',
                )
                analyze_exception(config, RuntimeError(base))
                openai.assert_called_once_with(
                    api_key='fake-key', base_url=base, default_headers=expected,
                )

                openai.reset_mock()
                report, attempts = service._generate_report({
                    'llm_api_key': 'fake-key',
                    'llm_api_base': base,
                    'llm_model': 'test-model',
                }, {'demo': 1})
                self.assertEqual(('测试结果', 1), (report, attempts))
                openai.assert_called_once_with(
                    api_key='fake-key', base_url=base, default_headers=expected,
                )
