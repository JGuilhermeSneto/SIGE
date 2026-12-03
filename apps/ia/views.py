import asyncio
import json
import sys
import threading

from asgiref.sync import sync_to_async
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django.utils import timezone
from django.shortcuts import get_object_or_404, render
from django.http import JsonResponse, StreamingHttpResponse
from django.contrib.auth.decorators import login_required

from .models import SessaoAssistente, MensagemAssistente, PropostaDecisao
from .services import (
    perguntar,
    perguntar_stream,
    aquecer_modelo_async,
    montar_contexto,
    verificar_disponibilidade_llm,
    detectar_tipo_pergunta,
    diagnosticar_enturmacao,
    gerar_propostas_enturmacao,
    diagnosticar_infraestrutura,
    gerar_propostas_infraestrutura,
    diagnosticar_financeiro,
    gerar_propostas_financeiro,
)


@login_required
def dashboard_ia(request):
    """
    View visual principal do Dashboard de Apoio à Decisão (DSS) do ELISE IA.
    Renderiza os 3 motores analíticos, as propostas Human-in-the-Loop e o chat assistente.
    """
    llm_status = verificar_disponibilidade_llm()
    if llm_status.get("disponivel") and llm_status.get("modelo_presente") and "test" not in sys.argv:
        aquecer_modelo_async()

    # Diagnósticos dos 3 Motores
    diag_m1 = diagnosticar_enturmacao(ano=2026)
    diag_m2 = diagnosticar_infraestrutura()
    diag_m3 = diagnosticar_financeiro(ano=2026)

    # Propostas de Decisão registradas
    propostas_qs = PropostaDecisao.objects.all().order_by("-criado_em")
    total_pendentes = propostas_qs.filter(status="PENDENTE").count()
    total_aprovadas = propostas_qs.filter(status="APROVADA").count()
    total_rejeitadas = propostas_qs.filter(status="REJEITADA").count()

    contexto = {
        "llm_status": llm_status,
        "diag_m1": diag_m1,
        "diag_m2": diag_m2,
        "diag_m3": diag_m3,
        "propostas": propostas_qs,
        "total_pendentes": total_pendentes,
        "total_aprovadas": total_aprovadas,
        "total_rejeitadas": total_rejeitadas,
    }
    return render(request, "ia/dashboard.html", contexto)


@login_required
def relatorio_executivo_dss(request):
    """
    Gera visão executiva formatada para impressão/PDF do parecer do Conselho Escolar,
    consolidando diagnósticos dos 3 motores e a memória formal de deliberações (Human-in-the-Loop).
    """
    llm_status = verificar_disponibilidade_llm()
    diag_m1 = diagnosticar_enturmacao(ano=2026)
    diag_m2 = diagnosticar_infraestrutura()
    diag_m3 = diagnosticar_financeiro(ano=2026)

    propostas_aprovadas = PropostaDecisao.objects.filter(status="APROVADA").order_by("-decidido_em")
    propostas_pendentes = PropostaDecisao.objects.filter(status="PENDENTE").order_by("-criado_em")

    contexto = {
        "llm_status": llm_status,
        "diag_m1": diag_m1,
        "diag_m2": diag_m2,
        "diag_m3": diag_m3,
        "propostas_aprovadas": propostas_aprovadas,
        "propostas_pendentes": propostas_pendentes,
        "data_emissao": timezone.now(),
        "gestor_emissor": request.user,
    }
    return render(request, "ia/relatorio_executivo.html", contexto)


def assistente_status(request):
    """
    Endpoint simples legado/compatibilidade para checagem rápida de status.
    """
    disponibilidade = verificar_disponibilidade_llm()
    return JsonResponse({
        "status": "ready",
        "assistant": "ELISE IA",
        "version": "1.0.0",
        "usuario": request.user.username if request.user.is_authenticated else "anonimo",
        "llm": disponibilidade,
    })


class StatusIAView(APIView):
    """
    Retorna o status completo do assistente, host Ollama e modelo Llama 3.1.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        info_llm = verificar_disponibilidade_llm()
        sessoes_ativas = SessaoAssistente.objects.filter(usuario=request.user, ativo=True).count()
        propostas_pendentes = PropostaDecisao.objects.filter(status="PENDENTE").count()
        propostas_aprovadas = PropostaDecisao.objects.filter(status="APROVADA").count()
        propostas_rejeitadas = PropostaDecisao.objects.filter(status="REJEITADA").count()

        return Response({
            "status": "online" if info_llm.get("disponivel") else "offline",
            "assistant": "ELISE IA - Apoio à Decisão",
            "usuario": request.user.username,
            "disponivel": info_llm.get("disponivel", False),
            "modelo_configurado": info_llm.get("modelo_configurado"),
            "llm": info_llm,
            "motores": {
                "enturmacao": {"ativo": True, "descricao": "Motor 1 — Enturmação e Balanceamento"},
                "infraestrutura": {"ativo": True, "descricao": "Motor 2 — Infraestrutura e Ocupação de Salas"},
                "financeiro": {"ativo": True, "descricao": "Motor 3 — Sustentabilidade Financeira de Turmas"},
            },
            "metricas": {
                "sessoes_ativas": sessoes_ativas,
                "propostas_pendentes": propostas_pendentes,
                "propostas_aprovadas": propostas_aprovadas,
                "propostas_rejeitadas": propostas_rejeitadas,
            },
            "aviso": "Protótipo experimental de IA em ambiente de validação."
        })


def _preparar_contexto_e_sessao(user, pergunta, sessao_id, tipo_solicitado, proposta_id=None):
    """
    Prepara sessão de chat, resolve o domínio e injeta contexto determinístico,
    anexando opcionalmente uma PropostaDecisao submetida para análise da IA.
    """
    proposta = None
    if proposta_id:
        proposta = get_object_or_404(PropostaDecisao, id=proposta_id)

    pergunta_final = (pergunta or "").strip()
    if proposta and not pergunta_final:
        pergunta_final = (
            f"Analise a proposta '{proposta.titulo}' com base nos dados reais do ELISE "
            "e indique viabilidade, pontos positivos, riscos e se recomenda aprovar."
        )

    if tipo_solicitado in ["AUTO", None, ""]:
        if proposta and proposta.tipo in ["ENTURMACAO", "INFRAESTRUTURA", "FINANCEIRO", "GERAL"]:
            tipo_contexto = proposta.tipo
        else:
            tipo_contexto = detectar_tipo_pergunta(pergunta_final)
    elif tipo_solicitado == "GERAL" and not proposta:
        tipo_contexto = detectar_tipo_pergunta(pergunta_final)
    else:
        tipo_contexto = tipo_solicitado

    if sessao_id:
        sessao = get_object_or_404(SessaoAssistente, id=sessao_id, usuario=user)
    else:
        titulo_auto = (pergunta_final[:40] + "...") if len(pergunta_final) > 40 else pergunta_final
        sessao = SessaoAssistente.objects.create(
            usuario=user,
            titulo=titulo_auto,
        )

    contexto = montar_contexto(usuario=user, tipo=tipo_contexto)
    if proposta:
        bloco_proposta = (
            "\n\n--- PROPOSTA SUBMETIDA PARA ANÁLISE DA IA ---\n"
            f"ID: #{proposta.id} | Área: {proposta.get_tipo_display()} | Status: {proposta.get_status_display()}\n"
            f"Título: {proposta.titulo}\n"
            f"Descrição: {proposta.descricao}\n"
            f"Justificativa: {proposta.justificativa}\n"
            "--- FIM DA PROPOSTA ---"
        )
        contexto = f"{contexto}{bloco_proposta}"

    MensagemAssistente.objects.create(
        sessao=sessao,
        papel="user",
        conteudo=pergunta_final,
        contexto_utilizado=contexto,
    )
    return sessao, contexto, tipo_contexto, pergunta_final, proposta


def _registrar_resposta_e_vincular_proposta(sessao, conteudo, latencia, proposta=None, sucesso=True):
    """Persiste a resposta da IA e vincula a sessão/análise à PropostaDecisao avaliada."""
    MensagemAssistente.objects.create(
        sessao=sessao,
        papel="assistant",
        conteudo=conteudo,
        latencia_segundos=latencia,
    )
    if proposta and sucesso and conteudo:
        dados = dict(proposta.dados_proposta or {})
        dados["ultima_analise_ia"] = conteudo
        dados["ultima_sessao_id"] = sessao.id
        proposta.dados_proposta = dados
        if not proposta.sessao_id:
            proposta.sessao = sessao
        proposta.save(update_fields=["sessao", "dados_proposta"])


class AssistenteChatView(APIView):
    """
    Endpoint principal de diálogo com o assistente (conforme Código 4 do TCC).
    Recebe a pergunta (ou proposta_id), injeta o contexto determinístico,
    executa a inferência e registra a auditoria completa da interação.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        pergunta = request.data.get("pergunta", "").strip()
        sessao_id = request.data.get("sessao_id")
        tipo_solicitado = request.data.get("tipo", "AUTO")
        proposta_id = request.data.get("proposta_id")

        if not pergunta and not proposta_id:
            return Response(
                {"erro": "Informe uma pergunta ou uma proposta para o assistente analisar."},
                status=status.HTTP_400_BAD_REQUEST
            )

        sessao, contexto, tipo_contexto, pergunta_final, proposta = _preparar_contexto_e_sessao(
            user=request.user,
            pergunta=pergunta,
            sessao_id=sessao_id,
            tipo_solicitado=tipo_solicitado,
            proposta_id=proposta_id,
        )

        resultado = perguntar(pergunta=pergunta_final, contexto=contexto)

        _registrar_resposta_e_vincular_proposta(
            sessao=sessao,
            conteudo=resultado["resposta"],
            latencia=resultado.get("latencia_segundos"),
            proposta=proposta,
            sucesso=resultado.get("sucesso", True),
        )

        return Response({
            "sucesso": resultado.get("sucesso", True),
            "sessao_id": sessao.id,
            "proposta_id": proposta.id if proposta else None,
            "tipo_contexto_aplicado": tipo_contexto,
            "resposta": resultado["resposta"],
            "latencia_segundos": resultado.get("latencia_segundos"),
            "modelo": resultado.get("modelo"),
            "aviso": resultado.get("aviso", "Protótipo experimental: valide as sugestões."),
        })


@sync_to_async
def _preparar_chat_stream(user, pergunta, sessao_id, tipo_solicitado, proposta_id=None):
    """Wrapper assíncrono para preparar sessão, contexto e vínculo com proposta."""
    return _preparar_contexto_e_sessao(user, pergunta, sessao_id, tipo_solicitado, proposta_id=proposta_id)


@sync_to_async
def _salvar_resposta_stream(sessao, conteudo, latencia, proposta=None, sucesso=True):
    """Wrapper assíncrono para persistir a resposta do streaming e atualizar a proposta."""
    _registrar_resposta_e_vincular_proposta(sessao, conteudo, latencia, proposta=proposta, sucesso=sucesso)


async def assistente_chat_stream(request):
    """
    Endpoint assíncrono em streaming (NDJSON) para o chat web do ELISE IA.
    Emite tokens incrementalmente sob Daphne/ASGI para reduzir a espera percebida.
    """
    if request.method != "POST":
        return JsonResponse({"erro": "Método não permitido."}, status=405)

    user = await request.auser()
    if not user.is_authenticated:
        return JsonResponse({"erro": "Autenticação necessária."}, status=401)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"erro": "Corpo JSON inválido."}, status=400)

    pergunta = (payload.get("pergunta") or "").strip()
    sessao_id = payload.get("sessao_id")
    tipo_solicitado = payload.get("tipo", "AUTO")
    proposta_id = payload.get("proposta_id")

    if not pergunta and not proposta_id:
        return JsonResponse({"erro": "Informe uma pergunta ou uma proposta para analisar."}, status=400)

    sessao, contexto, tipo_contexto, pergunta_final, proposta = await _preparar_chat_stream(
        user, pergunta, sessao_id, tipo_solicitado, proposta_id=proposta_id
    )

    async def gerar_eventos():
        loop = asyncio.get_running_loop()
        fila = asyncio.Queue()

        def produzir():
            try:
                for evento in perguntar_stream(pergunta=pergunta_final, contexto=contexto):
                    loop.call_soon_threadsafe(fila.put_nowait, evento)
            finally:
                loop.call_soon_threadsafe(fila.put_nowait, None)

        threading.Thread(target=produzir, daemon=True).start()

        yield json.dumps(
            {
                "type": "meta",
                "sessao_id": sessao.id,
                "proposta_id": proposta.id if proposta else None,
                "tipo_contexto_aplicado": tipo_contexto,
            },
            ensure_ascii=False,
        ) + "\n"

        while True:
            evento = await fila.get()
            if evento is None:
                break
            if evento.get("type") == "done":
                await _salvar_resposta_stream(
                    sessao,
                    evento.get("resposta", ""),
                    evento.get("latencia_segundos"),
                    proposta=proposta,
                    sucesso=evento.get("sucesso", True),
                )
                evento["sessao_id"] = sessao.id
                evento["proposta_id"] = proposta.id if proposta else None
                evento["tipo_contexto_aplicado"] = tipo_contexto
            yield json.dumps(evento, ensure_ascii=False) + "\n"

    resposta = StreamingHttpResponse(
        gerar_eventos(),
        content_type="application/x-ndjson; charset=utf-8",
    )
    resposta["Cache-Control"] = "no-cache"
    resposta["X-Accel-Buffering"] = "no"
    return resposta


class PropostaDecisaoListView(APIView):
    """
    Lista propostas de decisão do DSS ou dispara geração automática a partir dos motores.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        status_filtro = request.query_params.get("status")
        tipo_filtro = request.query_params.get("tipo")

        qs = PropostaDecisao.objects.all().order_by("-criado_em")
        if status_filtro:
            qs = qs.filter(status=status_filtro.upper())
        if tipo_filtro:
            qs = qs.filter(tipo=tipo_filtro.upper())

        propostas = [
            {
                "id": p.id,
                "tipo": p.tipo,
                "titulo": p.titulo,
                "descricao": p.descricao,
                "justificativa": p.justificativa,
                "dados_proposta": p.dados_proposta,
                "status": p.status,
                "status_display": p.get_status_display(),
                "decidido_por": p.decidido_por.username if p.decidido_por else None,
                "decidido_em": p.decidido_em,
                "observacao_gestor": p.observacao_gestor,
                "criado_em": p.criado_em,
            }
            for p in qs
        ]
        return Response({"total": len(propostas), "propostas": propostas})

    def post(self, request):
        """Dispara a execução de diagnóstico e geração de propostas dos motores."""
        motor = request.data.get("motor", "TODOS").upper()
        ano = int(request.data.get("ano", 2026))

        novas = []
        if motor in ["MOTOR1", "ENTURMACAO", "TODOS"]:
            novas.extend(gerar_propostas_enturmacao(ano=ano, persistir=True, usuario=request.user))
        if motor in ["MOTOR2", "INFRAESTRUTURA", "TODOS"]:
            novas.extend(gerar_propostas_infraestrutura(persistir=True, usuario=request.user))
        if motor in ["MOTOR3", "FINANCEIRO", "TODOS"]:
            novas.extend(gerar_propostas_financeiro(ano=ano, persistir=True, usuario=request.user))

        return Response({
            "mensagem": f"{len(novas)} proposta(s) gerada(s) ou atualizada(s) pelos motores de apoio à decisão.",
            "total_geradas": len(novas),
            "propostas": [p.id for p in novas]
        })


class PropostaManualCreateView(APIView):
    """
    Permite ao gestor criar uma proposta de decisão manualmente no painel
    e vinculá-la a uma sessão de chat para análise assistida pela IA.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        titulo = (request.data.get("titulo") or "").strip()
        descricao = (request.data.get("descricao") or "").strip()
        justificativa = (request.data.get("justificativa") or "").strip()
        tipo = (request.data.get("tipo") or "GERAL").upper()
        sessao_id = request.data.get("sessao_id")

        if not titulo or not descricao:
            return Response(
                {"erro": "Informe título e descrição da proposta."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        tipos_validos = {choice[0] for choice in PropostaDecisao.TIPO_CHOICES}
        if tipo not in tipos_validos:
            tipo = "GERAL"

        sessao = None
        if sessao_id:
            sessao = get_object_or_404(SessaoAssistente, id=sessao_id, usuario=request.user)

        if not justificativa:
            justificativa = "Proposta submetida pelo gestor para análise de viabilidade assistida pelo ELISE IA."

        proposta = PropostaDecisao.objects.create(
            sessao=sessao,
            tipo=tipo,
            titulo=titulo,
            descricao=descricao,
            justificativa=justificativa,
            status="PENDENTE",
            dados_proposta={
                "origem": "GESTOR",
                "criado_por": request.user.username,
            },
        )

        return Response(
            {
                "mensagem": "Proposta criada com sucesso e pronta para análise.",
                "proposta": {
                    "id": proposta.id,
                    "tipo": proposta.tipo,
                    "titulo": proposta.titulo,
                    "descricao": proposta.descricao,
                    "justificativa": proposta.justificativa,
                    "status": proposta.status,
                    "status_display": proposta.get_status_display(),
                    "sessao_id": proposta.sessao_id,
                    "criado_em": proposta.criado_em.strftime("%d/%m/%Y %H:%M"),
                    "dados_proposta": proposta.dados_proposta,
                },
            },
            status=status.HTTP_201_CREATED,
        )


class PropostaDecisaoAcaoView(APIView):
    """
    Human-in-the-Loop: permite ao gestor aprovar ou rejeitar formalmente
    uma proposta sugerida pelo DSS.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        proposta = get_object_or_404(PropostaDecisao, pk=pk)
        acao = request.data.get("acao", "").upper()
        observacao = request.data.get("observacao", "")

        if acao not in ["APROVAR", "REJEITAR"]:
            return Response(
                {"erro": "Ação inválida. Escolha 'APROVAR' ou 'REJEITAR'."},
                status=status.HTTP_400_BAD_REQUEST
            )

        proposta.status = "APROVADA" if acao == "APROVAR" else "REJEITADA"
        proposta.decidido_por = request.user
        proposta.decidido_em = timezone.now()
        if observacao:
            proposta.observacao_gestor = observacao
        proposta.save()

        return Response({
            "mensagem": f"Proposta '{proposta.titulo}' {proposta.get_status_display().lower()} com sucesso.",
            "status": proposta.status,
            "decidido_em": proposta.decidido_em,
            "decidido_por": request.user.username,
        })
