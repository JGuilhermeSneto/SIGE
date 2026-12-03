"""
Testes de Integração das Views e Endpoints REST do Módulo ELISE IA.
Valida renderização de templates, controle de acesso e fluxo deliberativo via HTTP.
"""

import json
from unittest.mock import patch
from asgiref.sync import async_to_sync
from django.test import TestCase, Client
from django.contrib.auth import get_user_model

from apps.ia.models import PropostaDecisao, MensagemAssistente
from apps.ia.services.llm_service import resposta_rapida_conversacional

User = get_user_model()


class EliseIAViewsTestCase(TestCase):
    """Testes dos endpoints e interfaces do DSS ELISE IA."""

    def setUp(self):
        self.gestor = User.objects.create_user(
            username="gestor_views_test",
            password="senha_segura_123",
            first_name="Gestor",
            last_name="Escola"
        )
        self.client = Client()
        self.client.force_login(self.gestor)

        self.proposta_teste = PropostaDecisao.objects.create(
            tipo="ENTURMACAO",
            titulo="Proposta de Teste Views",
            descricao="Cenário de teste para views",
            justificativa="Justificativa técnica para teste de API.",
            status="PENDENTE"
        )

    def test_dashboard_ia_autenticado_retorna_200(self):
        """Usuário autenticado acessa /ia/ e recebe HTML do dashboard."""
        response = self.client.get("/ia/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response["Content-Type"])
        self.assertContains(response, "Apoio à Decisão")

    def test_relatorio_executivo_autenticado_retorna_200(self):
        """Usuário autenticado acessa /ia/relatorio/ e recebe HTML de impressão do conselho."""
        response = self.client.get("/ia/relatorio/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response["Content-Type"])
        self.assertContains(response, "Parecer Executivo")
        self.assertContains(response, "Colégio Modelo")

    def test_dashboard_ia_anonimo_redireciona(self):
        """Usuário anônimo é redirecionado para a tela de login."""
        anon_client = Client()
        response = anon_client.get("/ia/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response["Location"])

    def test_endpoint_status_simples(self):
        """GET /ia/status/ retorna JSON com metadados do assistente."""
        response = self.client.get("/ia/status/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        dados = response.json()
        self.assertEqual(dados["assistant"], "ELISE IA")
        self.assertIn("llm", dados)

    def test_endpoint_status_detalhado_exibe_motores(self):
        """GET /ia/status/detalhado/ expõe metadados dos 3 motores."""
        response = self.client.get("/ia/status/detalhado/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        dados = response.json()
        self.assertIn("motores", dados)
        self.assertIn("enturmacao", dados["motores"])
        self.assertIn("infraestrutura", dados["motores"])
        self.assertIn("financeiro", dados["motores"])

    def test_endpoint_listar_propostas(self):
        """GET /ia/propostas/ retorna a lista de propostas ativas."""
        response = self.client.get("/ia/propostas/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        dados = response.json()
        self.assertTrue(dados["total"] >= 1)
        self.assertEqual(dados["propostas"][0]["id"], self.proposta_teste.id)

    def test_endpoint_aprovar_proposta_human_in_the_loop(self):
        """POST /ia/propostas/<pk>/acao/ homologa a decisão formalmente."""
        url = f"/ia/propostas/{self.proposta_teste.id}/acao/"
        payload = {
            "acao": "APROVAR",
            "observacao": "Decisão homologada no teste de regressão."
        }
        response = self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_HOST="localhost"
        )
        self.assertEqual(response.status_code, 200)
        dados = response.json()
        self.assertEqual(dados["status"], "APROVADA")

        # Verifica persistência no banco
        self.proposta_teste.refresh_from_db()
        self.assertEqual(self.proposta_teste.status, "APROVADA")
        self.assertEqual(self.proposta_teste.decidido_por, self.gestor)
        self.assertEqual(self.proposta_teste.observacao_gestor, "Decisão homologada no teste de regressão.")

    def test_endpoint_chat_stream_anonimo_retorna_401(self):
        """POST /ia/chat/stream/ sem autenticação deve retornar 401."""
        anon_client = Client()
        response = anon_client.post(
            "/ia/chat/stream/",
            data=json.dumps({"pergunta": "Quantas turmas existem?"}),
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 401)

    @patch("apps.ia.views.perguntar_stream")
    def test_endpoint_chat_stream_retorna_ndjson_e_persiste(self, mock_stream):
        """POST /ia/chat/stream/ transmite chunks em NDJSON e salva histórico."""
        mock_stream.return_value = iter([
            {"type": "chunk", "content": "Existem "},
            {"type": "chunk", "content": "4 turmas."},
            {
                "type": "done",
                "sucesso": True,
                "resposta": "Existem 4 turmas.",
                "latencia_segundos": 1.25,
                "modelo": "llama3.1:8b",
                "aviso": "Protótipo experimental",
            },
        ])
        response = self.client.post(
            "/ia/chat/stream/",
            data=json.dumps({"pergunta": "Quantas turmas existem?", "tipo": "AUTO"}),
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 200)

        async def _ler_stream(stream):
            partes = []
            async for chunk in stream:
                partes.append(chunk)
            return b"".join(partes)

        raw = (
            async_to_sync(_ler_stream)(response.streaming_content)
            if hasattr(response.streaming_content, "__aiter__")
            else b"".join(response.streaming_content)
        )
        linhas = [
            json.loads(line)
            for line in raw.decode("utf-8").splitlines()
            if line.strip()
        ]
        tipos_eventos = [ev["type"] for ev in linhas]
        self.assertIn("meta", tipos_eventos)
        self.assertIn("chunk", tipos_eventos)
        self.assertIn("done", tipos_eventos)
        self.assertEqual(MensagemAssistente.objects.filter(papel="assistant", conteudo="Existem 4 turmas.").count(), 1)

    def test_saudacao_amigavel_instantanea_sem_bloquear_perguntas(self):
        """Saudações simples respondem de forma amigável; perguntas analíticas seguem para LLM."""
        resp_ola = resposta_rapida_conversacional("Olá!")
        self.assertIsNotNone(resp_ola)
        self.assertIn("Como posso ajudar", resp_ola)

        resp_pergunta = resposta_rapida_conversacional("Olá, quais turmas estão sublotadas?")
        self.assertIsNone(resp_pergunta)

    def test_criar_proposta_manual_gestor(self):
        """POST /ia/propostas/criar/ cria PropostaDecisao pendente com origem GESTOR."""
        payload = {
            "tipo": "ENTURMACAO",
            "titulo": "Remanejar 4 alunos do 1º A para 1º B",
            "descricao": "Proposta manual do gestor para equilibrar as turmas.",
        }
        response = self.client.post(
            "/ia/propostas/criar/",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 201)
        dados = response.json()["proposta"]
        self.assertEqual(dados["status"], "PENDENTE")
        self.assertEqual(dados["dados_proposta"]["origem"], "GESTOR")
        self.assertTrue(PropostaDecisao.objects.filter(id=dados["id"]).exists())

    @patch("apps.ia.views.perguntar_stream")
    def test_analisar_proposta_no_chat_vincula_sessao_e_salva_parecer(self, mock_stream):
        """POST /ia/chat/stream/ com proposta_id vincula sessao e salva parecer da IA."""
        mock_stream.return_value = iter([
            {"type": "chunk", "content": "Proposta viável com base nos dados."},
            {
                "type": "done",
                "sucesso": True,
                "resposta": "Proposta viável com base nos dados.",
                "latencia_segundos": 1.1,
                "modelo": "llama3.1:8b",
                "aviso": "Protótipo experimental",
            },
        ])
        response = self.client.post(
            "/ia/chat/stream/",
            data=json.dumps({"proposta_id": self.proposta_teste.id}),
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 200)

        async def _ler_stream(stream):
            partes = []
            async for chunk in stream:
                partes.append(chunk)
            return b"".join(partes)

        if hasattr(response.streaming_content, "__aiter__"):
            async_to_sync(_ler_stream)(response.streaming_content)
        else:
            b"".join(response.streaming_content)

        self.proposta_teste.refresh_from_db()
        self.assertIsNotNone(self.proposta_teste.sessao)
        self.assertEqual(
            self.proposta_teste.dados_proposta.get("ultima_analise_ia"),
            "Proposta viável com base nos dados.",
        )

