from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from apps.ia.services import llm_service


class GroqLLMServiceTestCase(SimpleTestCase):
    def setUp(self):
        self.patches = [
            patch.object(llm_service, "PROVIDER", "groq"),
            patch.object(llm_service, "API_KEY", "test-key"),
            patch.object(llm_service, "API_BASE_URL", "https://api.groq.test/openai/v1"),
            patch.object(llm_service, "MODELO", "openai/gpt-oss-20b"),
            patch.object(llm_service, "MAX_TOKENS", 512),
            patch.object(llm_service, "REASONING_EFFORT", "low"),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    @patch("apps.ia.services.llm_service.requests.post")
    def test_perguntar_usa_api_groq(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": "Resposta da Groq"}}]
        }
        mock_post.return_value = response

        resultado = llm_service.perguntar("Qual o saldo?", "Saldo: 100")

        self.assertTrue(resultado["sucesso"])
        self.assertEqual(resultado["resposta"], "Resposta da Groq")
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(
            args[0],
            "https://api.groq.test/openai/v1/chat/completions",
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(kwargs["json"]["model"], "openai/gpt-oss-20b")
        self.assertEqual(kwargs["json"]["stream"], False)
        self.assertEqual(kwargs["json"]["max_tokens"], 512)
        self.assertEqual(kwargs["json"]["reasoning_effort"], "low")

    @patch("apps.ia.services.llm_service.requests.get")
    def test_verificar_disponibilidade_usa_modelos_groq(self, mock_get):
        response = Mock()
        response.json.return_value = {
            "data": [{"id": "openai/gpt-oss-20b"}]
        }
        mock_get.return_value = response

        resultado = llm_service.verificar_disponibilidade_llm()

        self.assertTrue(resultado["disponivel"])
        self.assertTrue(resultado["modelo_presente"])
        mock_get.assert_called_once_with(
            "https://api.groq.test/openai/v1/models",
            headers={"Authorization": "Bearer test-key", "Content-Type": "application/json"},
            timeout=llm_service.STATUS_TIMEOUT,
        )

    @patch("apps.ia.services.llm_service.requests.post")
    def test_perguntar_stream_processa_eventos_groq(self, mock_post):
        response = Mock()
        response.iter_lines.return_value = [
            'data: {"choices":[{"delta":{"content":"Ol\\u00e1"}}]}'.encode("utf-8"),
            'data: {"choices":[{"delta":{"content":"!"}}]}'.encode("utf-8"),
            "data: [DONE]".encode("utf-8"),
        ]
        mock_post.return_value = response

        eventos = list(llm_service.perguntar_stream("Qual o saldo?"))

        self.assertEqual(eventos[0], {"type": "chunk", "content": "Olá"})
        self.assertEqual(eventos[1], {"type": "chunk", "content": "!"})
        self.assertEqual(eventos[-1]["type"], "done")
        self.assertTrue(eventos[-1]["sucesso"])
        self.assertEqual(eventos[-1]["resposta"], "Olá!")
        self.assertEqual(mock_post.call_args.kwargs["json"]["stream"], True)

    @patch("apps.ia.services.llm_service.requests.post")
    def test_perguntar_usa_reasoning_quando_content_vazio(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "choices": [{
                "message": {
                    "content": "",
                    "reasoning": "Resposta de contingência",
                }
            }]
        }
        mock_post.return_value = response

        resultado = llm_service.perguntar("Qual o saldo?", "Saldo: 100")

        self.assertTrue(resultado["sucesso"])
        self.assertEqual(resultado["resposta"], "Resposta de contingência")

    @patch("apps.ia.services.llm_service.requests.post")
    def test_perguntar_vazio_retorna_contingencia(self, mock_post):
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": "", "reasoning": ""}}]
        }
        mock_post.return_value = response

        resultado = llm_service.perguntar("Qual o saldo?", "Saldo: 100")

        self.assertTrue(resultado["sucesso"])
        self.assertEqual(
            resultado["resposta"],
            llm_service.RESPOSTA_VAZIA_CONTINGENCIA,
        )

    @patch("apps.ia.services.llm_service.requests.post")
    def test_stream_vazio_retorna_contingencia(self, mock_post):
        response = Mock()
        response.iter_lines.return_value = [
            'data: {"choices":[{"delta":{}}]}'.encode("utf-8"),
            "data: [DONE]".encode("utf-8"),
        ]
        mock_post.return_value = response

        eventos = list(llm_service.perguntar_stream("Qual o saldo?"))

        self.assertEqual(eventos[-1]["type"], "done")
        self.assertTrue(eventos[-1]["sucesso"])
        self.assertEqual(
            eventos[-1]["resposta"],
            llm_service.RESPOSTA_VAZIA_CONTINGENCIA,
        )
