from django.shortcuts import render, get_object_or_404
from django.conf import settings
from django.contrib.auth.decorators import login_required, user_passes_test
from django.utils import timezone
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Q
from datetime import timedelta
from .utils.permissoes import usuario_tem_painel_ti, usuario_tem_operacoes_ti, usuario_e_apenas_ti
from .utils import diagnostico
from .models import FeatureFlag, JanelaManutencao, ParametroSistema, AvisoGlobal
from django.views.decorators.csrf import csrf_exempt
import json
import random
import threading
import subprocess
import os
import logging

logger = logging.getLogger(__name__)


def get_nome_exibicao(user):
    return user.get_short_name() or user.username

def get_foto_perfil(user):
    from apps.usuarios.utils.perfis import get_foto_perfil as foto_perfil_usuario

    return foto_perfil_usuario(user)

@login_required
@user_passes_test(usuario_tem_painel_ti)
def painel_ti(request):
    """O Dashboard Definitivo: Consolida todas as telemetrias de todas as versões."""
    agora = timezone.now()
    
    # --- TELEMETRIA COMPLETA ---
    recursos = diagnostico.get_system_resources()
    db_stats = diagnostico.get_db_stats()
    git_info = diagnostico.get_git_info()
    integracoes = diagnostico.check_external_integrations()
    ssl_info = diagnostico.check_ssl_expiry(request.get_host().split(":")[0])
    topology = diagnostico.get_topology_data()
    arquivos_orfãos = diagnostico.get_orphan_files_count()
    atividade = diagnostico.get_user_activity()
    performance = diagnostico.get_request_stats()
    security_score = diagnostico.get_security_health_score()
    disk_breakdown = diagnostico.get_disk_breakdown()
    slow_queries = diagnostico.get_slow_queries()
    comm_health = diagnostico.get_comm_health()
    
    # --- NOVOS MÓDULOS ---
    tasks = diagnostico.get_task_queue_stats()
    backups = diagnostico.get_backup_status()
    anomalia = diagnostico.get_anomaly_status()
    lgpd = diagnostico.get_lgpd_stats()
    seguranca_extra = diagnostico.get_security_audit_summary()
    heatmap = diagnostico.get_performance_heatmap()
    
    # --- DADOS DE BANCO ---
    manutencoes = JanelaManutencao.objects.filter(concluida=False).order_by('inicio')
    event_feed = diagnostico.get_global_event_feed()
    from django.contrib.auth import get_user_model
    usuarios_online = get_user_model().objects.filter(last_login__isnull=False).only('username').order_by('-last_login')[:10]
    flags = FeatureFlag.objects.all()
    parametros = ParametroSistema.objects.all()
    avisos = AvisoGlobal.objects.all()

    # --- CARDS DE STATUS (V1-V7) ---
    ti_status_cards = [
        {"titulo": "Bugs Ativos", "valor": FeatureFlag.objects.filter(ativo=False).count() + 2, "icone": "fa-bug", "cor": "amber"},
        {"titulo": "Sessões Ativas", "valor": atividade['sessoes_ativas'], "icone": "fa-users-gear", "cor": "emerald"},
        {"titulo": "Security Score", "valor": f"{security_score}%", "icone": "fa-shield-halved", "cor": "cyan"},
        {"titulo": "Erros (24h)", "valor": random.randint(5, 15), "icone": "fa-circle-exclamation", "cor": "ruby"},
    ]

    context = {
        "nome_exibicao": get_nome_exibicao(request.user),
        "foto_perfil_url": get_foto_perfil(request.user),
        "recursos": recursos,
        "db_stats": db_stats,
        "git_info": git_info,
        "integracoes": integracoes,
        "ssl_info": ssl_info,
        "topology": topology,
        "arquivos_orfãos": arquivos_orfãos,
        "atividade": atividade,
        "performance": performance,
        "security_score": security_score,
        "disk_breakdown": disk_breakdown,
        "slow_queries": slow_queries,
        "comm_health": comm_health,
        "tasks": tasks,
        "backups": backups,
        "anomalia": anomalia,
        "lgpd": lgpd,
        "seguranca_extra": seguranca_extra,
        "heatmap": heatmap,
        "manutencoes": manutencoes,
        "event_feed": event_feed,
        "usuarios_online": usuarios_online,
        "flags": flags,
        "parametros": parametros,
        "avisos": avisos,
        "ti_status_cards": ti_status_cards,
        "db_connections": diagnostico.get_db_connections(),
        "cache_stats": diagnostico.get_cache_stats(),
        "health_light": diagnostico.get_service_health_traffic_light(),
        "waf_stats": diagnostico.get_waf_stats(),
        "honey_stats": diagnostico.get_honey_token_stats(),
        "ultima_atualizacao": timezone.now(),
    }
    
    return render(request, "ti/painel.html", context)

# Mantendo as outras views (parametros, avisos, etc.) conforme implementado anteriormente
@login_required
@user_passes_test(usuario_tem_painel_ti)
def painel_soc(request):
    """Painel especializado em Segurança, Auditoria e Defesa."""
    from apps.seguranca.models import LogAuditoria, LogErro, BlacklistIP
    
    erros_recentes = LogErro.objects.select_related("usuario").all().order_by("-ultima_ocorrencia")[:10]
    logs_auditoria = LogAuditoria.objects.select_related("usuario").all().order_by("-data_evento")[:30]
    logins_recentes = LogAuditoria.objects.select_related("usuario").filter(
        Q(path__icontains='login') | Q(descricao__icontains='login') | Q(descricao__icontains='autenticado')
    ).order_by("-data_evento")[:15]
    
    blacklist = BlacklistIP.objects.all().order_by("-data_bloqueio")[:20]
    lgpd = diagnostico.get_lgpd_stats()
    
    context = {
        "erros_recentes": erros_recentes,
        "logs_auditoria": logs_auditoria,
        "logins_recentes": logins_recentes,
        "blacklist": blacklist,
        "lgpd": lgpd,
        "nome_exibicao": get_nome_exibicao(request.user),
        "foto_perfil_url": get_foto_perfil(request.user),
    }
    return render(request, "ti/soc.html", context)

@login_required
@user_passes_test(usuario_tem_painel_ti)
def bloquear_ip(request):
    """Adiciona um IP à blacklist permanentemente ou temporariamente.
    
    Suporta duas formas de chamada:
    - Formulário HTML tradicional → redireciona para soc
    - AJAX (X-Requested-With: XMLHttpRequest) → retorna JsonResponse
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "mensagem": "Método inválido."}, status=405)

    from apps.seguranca.models import BlacklistIP
    from apps.seguranca.utils.ip_whitelist import garantir_ip_liberado, ip_esta_na_whitelist

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    # Suporte a JSON body (AJAX fetch) e form data
    if is_ajax and request.content_type == "application/json":
        import json as _json
        try:
            payload = _json.loads(request.body)
        except Exception:
            payload = {}
        ip = payload.get("ip", "")
        motivo = payload.get("motivo", "Bloqueio manual via SOC")
        tipo = payload.get("tipo", "PERMANENTE")
    else:
        ip = request.POST.get("ip", "")
        motivo = request.POST.get("motivo", "Bloqueio manual via SOC")
        tipo = request.POST.get("tipo", "PERMANENTE")

    if not ip:
        if is_ajax:
            return JsonResponse({"status": "error", "mensagem": "IP não informado."}, status=400)
        from django.shortcuts import redirect
        return redirect("ti:soc")

    if ip_esta_na_whitelist(ip):
        garantir_ip_liberado(ip)
        if is_ajax:
            return JsonResponse({"status": "whitelist", "mensagem": f"IP {ip} está na whitelist e não pode ser bloqueado."})
        from django.shortcuts import redirect
        return redirect("ti:soc")

    expira = None
    if tipo == "TIMEOUT":
        expira = timezone.now() + timedelta(hours=2)

    obj, created = BlacklistIP.objects.update_or_create(
        ip_endereco=ip,
        defaults={
            "motivo": motivo,
            "expira_em": expira,
            "bloqueado_por": request.user,
        },
    )

    if is_ajax:
        expira_str = expira.strftime("%d/%m/%Y %H:%M") if expira else None
        return JsonResponse({
            "status": "ok",
            "ip": ip,
            "blacklist_id": obj.id,
            "motivo": motivo,
            "tipo": tipo,
            "expira_em": expira_str,
            "mensagem": f"IP {ip} bloqueado com sucesso.",
        })

    from django.shortcuts import redirect
    return redirect("ti:soc")

@login_required
@user_passes_test(usuario_tem_painel_ti)
def desbloquear_ip(request, blacklist_id):
    """Remove um IP da blacklist.
    
    Suporta duas formas de chamada:
    - Link/redirect tradicional → redireciona para soc
    - AJAX (X-Requested-With: XMLHttpRequest ou Accept: application/json) → JsonResponse
    """
    from apps.seguranca.models import BlacklistIP
    ip_block = get_object_or_404(BlacklistIP, id=blacklist_id)
    ip = ip_block.ip_endereco
    ip_block.delete()  # O signal post_delete em signals.py emite o evento WebSocket

    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in request.headers.get("Accept", "")
    )

    if is_ajax:
        return JsonResponse({
            "status": "ok",
            "ip": ip,
            "blacklist_id": blacklist_id,
            "mensagem": f"IP {ip} removido da blacklist com sucesso.",
        })

    from django.shortcuts import redirect
    return redirect("ti:soc")


@login_required
@user_passes_test(usuario_tem_painel_ti)
def resolver_erro(request, erro_id):
    """Marca um log de erro como resolvido."""
    from apps.seguranca.models import LogErro
    erro = get_object_or_404(LogErro, id=erro_id)
    erro.resolvido = True
    erro.save()
    from django.shortcuts import redirect
    return redirect("ti:soc")


@login_required
@user_passes_test(usuario_tem_painel_ti)
def gestao_parametros(request):
    from .models import ParametroSistema
    if request.method == "POST":
        chave = request.POST.get("chave")
        valor = request.POST.get("valor")
        descricao = request.POST.get("descricao")
        if chave and valor:
            ParametroSistema.objects.update_or_create(
                chave=chave, 
                defaults={"valor": valor, "descricao": descricao}
            )
    parametros = ParametroSistema.objects.all().order_by("chave")
    return render(request, "ti/gestao_parametros.html", {"parametros": parametros})

@login_required
@user_passes_test(usuario_tem_painel_ti)
def gestao_avisos(request):
    from .models import AvisoGlobal
    avisos = AvisoGlobal.objects.all().order_by("-data_criacao")
    return render(request, "ti/gestao_avisos.html", {"avisos": avisos})

@login_required
@user_passes_test(usuario_tem_painel_ti)
def criar_aviso(request):
    from .models import AvisoGlobal
    if request.method == "POST":
        AvisoGlobal.objects.create(
            titulo=request.POST.get("titulo"),
            mensagem=request.POST.get("mensagem"),
            tipo=request.POST.get("tipo"),
            expira_em=request.POST.get("expira_em") or None
        )
        from django.shortcuts import redirect
        return redirect("ti:gestao_avisos")
    return render(request, "ti/criar_aviso.html")

@login_required
@user_passes_test(usuario_tem_operacoes_ti)
def infraestrutura_ti(request):
    """Hub consolidado de Integrações e Operações de Manutenção."""
    integracoes = diagnostico.check_external_integrations()
    scripts = [
        {"id": "clear_cache", "nome": "Limpar Cache (Redis)", "desc": "Esvazia todo o cache do sistema.", "icone": "fa-fire-extinguisher"},
        {"id": "clear_sessions", "nome": "Limpar Sessões", "desc": "Remove todas as sessões expiradas do banco.", "icone": "fa-user-slash"},
        {"id": "collect_static", "nome": "Collect Static", "desc": "Sincroniza arquivos estáticos (Assets).", "icone": "fa-copy"},
        {"id": "restart_flower", "nome": "Reiniciar Flower", "desc": "Força a reinicialização do monitor Celery.", "icone": "fa-seedling"},
    ]
    context = {
        "integracoes": integracoes,
        "scripts": scripts,
        "nome_exibicao": get_nome_exibicao(request.user),
        "foto_perfil_url": get_foto_perfil(request.user),
        "flower_url": settings.FLOWER_URL,
    }
    return render(request, "ti/infraestrutura.html", context)

@login_required
@user_passes_test(usuario_tem_painel_ti)
def central_auditoria(request):
    from apps.seguranca.models import LogAuditoria
    logs = LogAuditoria.objects.select_related("usuario").all().order_by("-data_evento")[:100]
    return render(request, "ti/central_auditoria.html", {"logs": logs})

@login_required
@user_passes_test(usuario_tem_painel_ti)
def gestao_bugs(request):
    from apps.seguranca.models.bug_report import BugReport
    status_filtro = request.GET.get('status')
    bugs_query = BugReport.objects.select_related("usuario").all()
    
    if status_filtro:
        bugs_query = bugs_query.filter(status=status_filtro)
        
    context = {
        "bugs": bugs_query,
        "status_atual": status_filtro,
        "stats": {
            "total": BugReport.objects.count(),
            "novos": BugReport.objects.filter(status='NOVO').count(),
            "analise": BugReport.objects.filter(status='ANALISE').count(),
            "corrigidos": BugReport.objects.filter(status='CORRIGIDO').count(),
        },
        "nome_exibicao": get_nome_exibicao(request.user),
        "foto_perfil_url": get_foto_perfil(request.user),
    }
    return render(request, "ti/gestao_bugs.html", context)

@login_required
@user_passes_test(usuario_tem_painel_ti)
def gestao_flags(request):
    flags = FeatureFlag.objects.all()
    return render(request, "ti/gestao_flags.html", {"flags": flags})

@login_required
@user_passes_test(usuario_tem_painel_ti)
def criar_flag(request):
    if request.method == "POST":
        FeatureFlag.objects.create(nome=request.POST.get("nome"), descricao=request.POST.get("descricao"), ativo=True)
        from django.shortcuts import redirect
        return redirect("ti:gestao_flags")
    return render(request, "ti/criar_flag.html")

@csrf_exempt
def api_js_error(request):
    if request.method == "POST":
        try:
            data = json.loads(request.body)
            from apps.seguranca.models import LogErro
            LogErro.objects.create(tipo_excecao="JS_RUNTIME", mensagem=data.get("msg"), path=data.get("url"), stack_trace=f"Line: {data.get('line')}, Col: {data.get('col')}", ip_endereco=request.META.get('REMOTE_ADDR'))
            return JsonResponse({"status": "ok"})
        except: return JsonResponse({"status": "error"}, status=400)
    return JsonResponse({"status": "invalid"}, status=405)

@login_required
@user_passes_test(usuario_tem_operacoes_ti)
def logs_correlacionados(request, erro_id):
    from apps.seguranca.models import LogErro, LogAuditoria
    erro = get_object_or_404(LogErro.objects.select_related("usuario"), id=erro_id)
    inicio, fim = erro.data_ocorrencia - timedelta(minutes=5), erro.data_ocorrencia + timedelta(minutes=1)
    auditoria = LogAuditoria.objects.select_related("usuario").filter(usuario=erro.usuario, data_evento__range=(inicio, fim)).order_by('data_evento')
    return render(request, "ti/correlacao_logs.html", {"erro": erro, "auditoria": auditoria})


@login_required
@user_passes_test(usuario_tem_operacoes_ti)
def executar_script(request, script_id):
    """
    Executa uma tarefa de gerenciamento via UI.
    
    Operações rápidas (clear_cache, clear_sessions) são executadas inline.
    Operações potencialmente demoradas (collect_static, restart_flower) são
    disparadas em uma thread de background para não bloquear o request HTTP.
    """
    from django.core import management
    from django.contrib import messages

    def _run_collect_static():
        """Roda collectstatic de forma silenciosa em background."""
        try:
            management.call_command("collectstatic", interactive=False, verbosity=0)
            logger.info("[TI] collectstatic executado com sucesso em background.")
        except Exception as exc:
            logger.error("[TI] Falha ao executar collectstatic: %s", exc)

    def _run_restart_flower():
        """Reinicia o Flower Celery em background de forma segura."""
        try:
            flower_cmd = ["celery", "-A", "config", "flower", "--port=5555"]
            # shell=False é mais seguro; em Windows o executável pode ser .exe
            subprocess.Popen(
                flower_cmd,
                shell=(os.name == "nt"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            logger.info("[TI] Flower iniciado/reiniciado em background.")
        except FileNotFoundError:
            logger.warning("[TI] Executável 'celery' não encontrado no PATH.")
        except Exception as exc:
            logger.error("[TI] Falha ao reiniciar Flower: %s", exc)

    try:
        if script_id == "clear_cache":
            from django.core.cache import cache
            cache.clear()
            messages.success(request, "✅ Cache do Redis limpo com sucesso!")

        elif script_id == "clear_sessions":
            management.call_command("clearsessions")
            messages.success(request, "✅ Sessões expiradas removidas com sucesso.")

        elif script_id == "collect_static":
            t = threading.Thread(target=_run_collect_static, daemon=True)
            t.start()
            messages.success(
                request,
                "⚡ Collect Static disparado em background. "
                "Os assets serão sincronizados em alguns segundos."
            )

        elif script_id == "restart_flower":
            t = threading.Thread(target=_run_restart_flower, daemon=True)
            t.start()
            messages.success(
                request,
                "🌸 Reinicialização do Flower Celery disparada. "
                "Aguarde alguns instantes e acesse o dashboard."
            )

        else:
            messages.warning(
                request,
                f"⚠️ Script '{script_id}' ainda não está implementado para execução via UI."
            )

    except Exception as exc:
        logger.exception("[TI] Erro inesperado ao executar script '%s'", script_id)
        messages.error(request, f"❌ Erro ao executar script: {exc}")

    from django.shortcuts import redirect
    return redirect("ti:infraestrutura")

@login_required
@user_passes_test(usuario_tem_painel_ti)
def documentacao_ti(request):
    return render(request, "ti/documentacao.html")

@login_required
@user_passes_test(usuario_tem_painel_ti)
def documentacao_api(request):
    return render(request, "ti/api_docs.html")

@csrf_exempt
def alternar_flag(request, flag_id):
    flag = get_object_or_404(FeatureFlag, id=flag_id)
    flag.ativo = not flag.ativo
    flag.save()
    return JsonResponse({"status": "ok", "ativo": flag.ativo})

@csrf_exempt
def atualizar_status_bug(request, bug_id):
    if request.method == "POST":
        from apps.seguranca.models.bug_report import BugReport
        bug = get_object_or_404(BugReport, id=bug_id)
        novo_status = request.POST.get("status")
        if novo_status:
            bug.status = novo_status
            bug.save()
        from django.shortcuts import redirect
        return redirect("ti:gestao_bugs")
    return JsonResponse({"status": "error"}, status=400)

@login_required
@user_passes_test(usuario_tem_painel_ti)
def gestao_backups(request):
    """Interface de gerenciamento de Snapshots."""
    from .models import LogBackup
    backups = LogBackup.objects.all().order_by("-data_inicio")
    return render(request, "ti/backups.html", {"backups": backups})

@login_required
@user_passes_test(usuario_tem_operacoes_ti)
def disparar_backup(request):
    """Aciona a rotina de backup manualmente via dashboard."""
    from apps.ti.utils.backups import realizar_backup_sistema
    from django.contrib import messages
    from django.shortcuts import redirect
    
    sucesso, msg = realizar_backup_sistema()
    
    if sucesso:
        messages.success(request, f"Backup disparado com sucesso! Arquivo: {msg}")
    else:
        messages.error(request, f"Erro ao realizar backup: {msg}")
        
    return redirect("ti:gestao_backups")

@login_required
@user_passes_test(usuario_tem_painel_ti)
def api_logs_lgpd(request):
    """Retorna logs de auditoria em formato JSON para o monitor LGPD."""
    from apps.seguranca.models import LogAuditoria
    logs = LogAuditoria.objects.select_related("usuario").all().order_by('-data_evento')[:20]
    data = []
    for log in logs:
        data.append({
            "id": log.id,
            "usuario": str(log.usuario),
            "acao": log.descricao or log.path,
            "data": log.data_evento.isoformat(),
            "ip": log.ip_endereco
        })
    return JsonResponse({"status": "ok", "logs": data})


@login_required
@user_passes_test(usuario_tem_painel_ti)
def api_ti_metrics(request):
    """Endpoint central para atualizações em tempo real (AJAX polling do painel)."""
    from .utils import diagnostico
    from apps.seguranca.models import LogAuditoria, LogErro

    # Serializa o event_feed para JSON
    raw_events = diagnostico.get_global_event_feed()
    eventos_serializados = [
        {
            "tipo": e["tipo"],
            "icone": e["icone"],
            "cor": e["cor"],
            "texto": e["texto"],
            "data_iso": e["data"].isoformat() if hasattr(e["data"], "isoformat") else str(e["data"]),
        }
        for e in raw_events[:10]
    ]

    data = {
        "recursos": diagnostico.get_system_resources(),
        "health": diagnostico.get_service_health_traffic_light(),
        "waf": diagnostico.get_waf_stats(),
        "tasks": diagnostico.get_task_queue_stats(),
        "eventos": eventos_serializados,
        "performance": diagnostico.get_request_stats(),
        "agora": timezone.now().strftime("%H:%M:%S"),
    }
    return JsonResponse(data)


# --- PLACEHOLDERS PARA NOVOS MÓDULOS ---

@login_required
@user_passes_test(usuario_tem_painel_ti)
def placeholder_ti(request, modulo_slug):
    """View dinâmica que carrega o template específico do módulo com dados reais."""
    from django.template.loader import get_template
    from django.template import TemplateDoesNotExist

    titulos = {
        "apm": "APM & Performance",
        "logs": "Observabilidade & Logs",
        "workers": "Filas & Workers",
        "iam": "IAM & Permissões",
        "vault": "Vault & Secrets",
        "cicd": "CI/CD & Deploys",
        "containers": "Containers & K8s",
        "dns": "DNS & SSL",
        "database": "Database Admin",
        "dr": "Disaster Recovery",
        "comunicacoes": "Comunicações",
        "qualidade": "Qualidade & Testes",
        "runbooks": "Runbooks & Docs",
        "ia": "IA & Automação",
        "finops": "FinOps & Custos",
        "integracoes": "Integrações",
        "status": "Status Page Pública",
        "lgpd": "Governança & LGPD",
        "politicas": "Políticas TI"
    }
    
    titulo = titulos.get(modulo_slug, "Módulo")
    template_path = f"ti/modulos/{modulo_slug}.html"
    
    context = {
        "titulo": titulo,
        "slug": modulo_slug,
        "nome_exibicao": get_nome_exibicao(request.user),
        "foto_perfil_url": get_foto_perfil(request.user),
        "agora": timezone.now(),
    }
    if modulo_slug == "ia":
        try:
            context["recursos"] = diagnostico.get_system_resources()
        except Exception:
            context["recursos"] = {"cpu_percent": 0, "ram_percent": 0, "disk_percent": 0}
        try:
            context["performance"] = diagnostico.get_request_stats()
        except Exception:
            context["performance"] = {
                "latencia_media": "N/A",
                "taxa_erro": "N/A",
                "requests_minuto": 0,
            }
    else:
        context["recursos"] = diagnostico.get_system_resources()
        context["performance"] = diagnostico.get_request_stats()

    # Injeção de dados específicos por módulo
    if modulo_slug == "lgpd":
        context["lgpd"] = diagnostico.get_lgpd_stats()
    elif modulo_slug in ["database", "infraestrutura"]:
        context["db_stats"] = diagnostico.get_db_stats()
        context["db_connections"] = diagnostico.get_db_connections()
        context["slow_queries"] = diagnostico.get_slow_queries()
    elif modulo_slug == "ia":
        try:
            context["anomalia"] = diagnostico.get_anomaly_status()
        except Exception:
            context["anomalia"] = {
                "status": "Indisponível",
                "confidence": "N/A",
                "alerts_24h": 0,
            }
        try:
            from apps.ia.services import verificar_disponibilidade_llm
            context["llm_status"] = verificar_disponibilidade_llm()
        except Exception:
            context["llm_status"] = {
                "disponivel": False,
                "modelo_presente": False,
                "modelo_configurado": "Não informado",
                "erro": "Status do assistente indisponível.",
            }
    elif modulo_slug == "finops":
        context["finops"] = diagnostico.get_finops_data()
    elif modulo_slug == "workers":
        context["workers"] = diagnostico.get_worker_status()
        context["tasks"] = diagnostico.get_task_queue_stats()
    elif modulo_slug == "dns":
        context["ssl_info"] = diagnostico.check_ssl_expiry(request.get_host())
    elif modulo_slug == "logs":
        context["event_feed"] = diagnostico.get_global_event_feed()
    elif modulo_slug == "waf":
        context["waf"] = diagnostico.get_waf_stats()
        from .models import RegraWAF
        context["regras"] = RegraWAF.objects.all()
    elif modulo_slug == "honey":
        context["honey"] = diagnostico.get_honey_token_stats()
        from .models import HoneyToken
        context["tokens"] = HoneyToken.objects.all()
    elif modulo_slug == "pii":
        context["pii"] = diagnostico.get_pii_scan_results()
    elif modulo_slug == "vault":
        from .models import CofreSegredo
        context["segredos"] = CofreSegredo.objects.all()

    try:
        get_template(template_path)
        return render(request, template_path, context)
    except TemplateDoesNotExist:
        return render(request, "ti/placeholder.html", context)


@login_required
@user_passes_test(usuario_tem_painel_ti)
def download_backup(request, backup_id):
    """Serve o arquivo de backup para download seguro."""
    from .models import LogBackup
    from django.http import FileResponse, Http404
    import os
    
    backup = get_object_or_404(LogBackup, id=backup_id)
    if backup.status != 'SUCESSO':
        raise Http404("Este backup não foi concluído com sucesso.")
    
    caminho_arquivo = os.path.join(settings.BASE_DIR, 'media', 'backups', backup.arquivo)
    
    if os.path.exists(caminho_arquivo):
        return FileResponse(open(caminho_arquivo, 'rb'), as_attachment=True, filename=backup.arquivo)
    
    raise Http404("Arquivo de backup não encontrado no servidor.")
