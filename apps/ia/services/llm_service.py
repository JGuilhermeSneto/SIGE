import json
import re
import time
import logging
import threading
from typing import Dict, Any, Iterator, Optional
import ollama
import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# Parâmetros padrão definidos no TCC (Seção 4.1 a 4.6), otimizados para CPU local
MODELO = getattr(settings, "ELISE_LLM_MODEL", "llama3.1:8b")
HOST = getattr(settings, "ELISE_LLM_HOST", "http://localhost:11434")
PROVIDER = getattr(settings, "ELISE_LLM_PROVIDER", "ollama").lower()
API_KEY = getattr(settings, "ELISE_LLM_API_KEY", "")
API_BASE_URL = getattr(
    settings,
    "ELISE_LLM_API_BASE_URL",
    "https://api.groq.com/openai/v1",
)
TEMPERATURA = getattr(settings, "ELISE_LLM_TEMPERATURE", 0.2)
CONTEXT_WINDOW = getattr(settings, "ELISE_LLM_CONTEXT_WINDOW", 1024)
MAX_TOKENS = getattr(settings, "ELISE_LLM_MAX_TOKENS", 512)
REASONING_EFFORT = getattr(settings, "ELISE_LLM_REASONING_EFFORT", "low")
KEEP_ALIVE = getattr(settings, "ELISE_LLM_KEEP_ALIVE", "60m")
TIMEOUT = getattr(settings, "ELISE_LLM_TIMEOUT", 600)
STATUS_TIMEOUT = getattr(settings, "ELISE_LLM_STATUS_TIMEOUT", 3)

_aquecimento_lock = threading.Lock()
_aquecimento_em_andamento = False

# Prompt de sistema amigável e compacto para reduzir o tempo na CPU sem perder rigor
PROMPT_SISTEMA = (
    "Você é o assistente amigável de apoio à decisão do ELISE (gestão escolar). "
    "Responda em PT-BR de forma cordial, acolhedora e objetiva (uma saudação curta e até 3 tópicos claros), "
    "usando apenas os DADOS DO ELISE e citando os valores exatos. Não invente dados; se faltarem dados, avise com educação. "
    "Apresente apenas sugestões para apoiar o gestor (protótipo experimental, dados anonimizados)."
)

RESPOSTA_VAZIA_CONTINGENCIA = (
    "Não consegui gerar uma resposta completa agora. "
    "Tente novamente em alguns segundos ou reformule a pergunta."
)

_TERMOS_ANALITICOS = (
    "turma", "aluno", "matricula", "matrícula", "enturma", "pcd", "aee",
    "sala", "lab", "ambiente", "patrimon", "patrimônio", "avaria", "equipament",
    "financ", "fatura", "mensal", "receita", "custo", "saldo", "inadimpl",
    "break", "deficit", "déficit", "livro", "bibliotec", "acervo", "escola",
    "quantos", "quantas", "quais", "qual", "indicador", "relatorio", "relatório",
    "proposta", "analis", "parecer", "viabilidade",
)


def resposta_rapida_conversacional(pergunta: str) -> Optional[str]:
    """
    Responde instantaneamente e de forma amigável a saudações e agradecimentos
    simples sem acionar a LLM na CPU. Perguntas analíticas seguem para a LLM.
    """
    texto = (pergunta or "").strip().lower()
    if not texto or len(texto) > 90:
        return None

    if any(termo in texto for termo in _TERMOS_ANALITICOS):
        return None

    limpo = re.sub(r"[!?.,:;]+", " ", texto).strip()
    tokens = limpo.split()

    if any(k in limpo for k in ("obrigad", "valeu", "agradec")):
        return (
            "Por nada! 😊 Fico feliz em ajudar.\n\n"
            "Se quiser consultar mais algum indicador de turmas, salas ou finanças, é só me avisar!"
        )

    saudacoes = (
        "oi", "ola", "olá", "opa", "bom dia", "boa tarde", "boa noite",
        "tudo bem", "como vai", "como esta", "como está", "ajuda",
        "quem e voce", "quem é você", "o que voce faz", "o que você faz",
        "como pode ajudar", "como você pode ajudar", "como voce pode ajudar",
    )
    if any(s in limpo for s in saudacoes) or (len(tokens) <= 2 and tokens[0] in {"oi", "ola", "olá", "hey", "hello"}):
        return (
            "Olá! Tudo bem por aí? 😊\n\n"
            "Sou o assistente do **ELISE** e estou aqui para facilitar o seu dia a dia na gestão escolar. "
            "Como posso ajudar hoje?\n"
            "• **Turmas e alunos**: equilíbrio entre turmas, lotação e distribuição PCD;\n"
            "• **Infraestrutura**: conservação das salas e itens que precisam de manutenção;\n"
            "• **Finanças**: ponto de equilíbrio (*break-even*), receitas e inadimplência.\n\n"
            "Pode me mandar sua pergunta ou clicar em uma das opções rápidas aqui embaixo!"
        )

    return None


def _opcoes_inferencia(contexto: str = "") -> Dict[str, Any]:
    """
    Monta o dicionário de opções do Ollama ajustando dinamicamente o num_ctx
    para economizar memória RAM e tempo de avaliação na CPU.
    """
    num_ctx = CONTEXT_WINDOW
    # Contextos abrangentes (ex.: GERAL ~3,3k chars) recebem janela de 1536 tokens
    if len(contexto) > 1800 and num_ctx < 1536:
        num_ctx = 1536

    opcoes: Dict[str, Any] = {
        "temperature": TEMPERATURA,
        "num_ctx": num_ctx,
        "num_predict": MAX_TOKENS,
    }
    num_thread = getattr(settings, "ELISE_LLM_NUM_THREADS", None)
    if num_thread:
        opcoes["num_thread"] = int(num_thread)
    return opcoes


def _montar_mensagens(pergunta: str, contexto: str = "") -> list[Dict[str, str]]:
    """Monta as mensagens system/user com o contexto determinístico do ELISE."""
    conteudo_usuario = (
        f"DADOS DO ELISE:\n{contexto if contexto else 'Nenhum dado específico carregado no momento.'}\n\n"
        f"PERGUNTA:\n{pergunta}"
    )
    return [
        {"role": "system", "content": PROMPT_SISTEMA},
        {"role": "user", "content": conteudo_usuario},
    ]


def get_client(timeout: Optional[int] = None) -> ollama.Client:
    """Retorna uma instância configurada do cliente Ollama."""
    return ollama.Client(host=HOST, timeout=timeout or TIMEOUT)


def _groq_headers() -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }


def _groq_payload(mensagens: list[Dict[str, str]], stream: bool = False) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "model": MODELO,
        "messages": mensagens,
        "temperature": TEMPERATURA,
        "max_tokens": MAX_TOKENS,
        "stream": stream,
    }
    if MODELO.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = REASONING_EFFORT
    return payload


def _groq_message_text(message: Dict[str, Any]) -> str:
    content = message.get("content") or ""
    if content:
        return content
    return message.get("reasoning") or ""


def _groq_url(endpoint: str) -> str:
    return f"{API_BASE_URL.rstrip('/')}/{endpoint.lstrip('/')}"


def aquecer_modelo_async() -> None:
    """
    Pré-carrega o modelo em memória RAM em segundo plano ao abrir o painel /ia/,
    evitando a espera de carga a frio (HDD -> RAM) na primeira pergunta do chat.
    """
    if PROVIDER == "groq":
        return

    global _aquecimento_em_andamento
    with _aquecimento_lock:
        if _aquecimento_em_andamento:
            return
        _aquecimento_em_andamento = True

    def _executar():
        global _aquecimento_em_andamento
        try:
            cliente = get_client(timeout=120)
            ativos = cliente.ps()
            modelos_ativos = getattr(ativos, "models", []) if hasattr(ativos, "models") else ativos.get("models", [])
            ja_carregado = any(
                MODELO in (getattr(m, "model", None) or getattr(m, "name", None) or (m.get("name", "") if isinstance(m, dict) else ""))
                for m in modelos_ativos
            )
            if not ja_carregado:
                cliente.generate(
                    model=MODELO,
                    prompt="",
                    options={"num_ctx": CONTEXT_WINDOW},
                    keep_alive=KEEP_ALIVE,
                )
        except Exception as e:
            logger.debug(f"Pré-aquecimento do modelo ignorado: {e}")
        finally:
            with _aquecimento_lock:
                _aquecimento_em_andamento = False

    threading.Thread(target=_executar, daemon=True).start()


def verificar_disponibilidade_llm() -> Dict[str, Any]:
    """
    Verifica se o provedor configurado está acessível e se o modelo está
    presente e disponível para inferência (com timeout curto).
    """
    try:
        if PROVIDER == "groq":
            if not API_KEY:
                raise RuntimeError("ELISE_LLM_API_KEY não configurada")

            resposta = requests.get(
                _groq_url("models"),
                headers=_groq_headers(),
                timeout=STATUS_TIMEOUT,
            )
            resposta.raise_for_status()
            dados = resposta.json()
            lista_nomes = [modelo.get("id") for modelo in dados.get("data", [])]
            return {
                "disponivel": True,
                "host": API_BASE_URL,
                "modelo_configurado": MODELO,
                "modelo_presente": MODELO in lista_nomes,
                "modelos_instalados": lista_nomes,
            }

        cliente = get_client(timeout=STATUS_TIMEOUT)
        modelos = cliente.list()
        # modelos pode retornar lista de dicts ou objeto ModelList
        lista_nomes = []
        if hasattr(modelos, "models"):
            lista_nomes = [m.model for m in modelos.models]
        elif isinstance(modelos, dict) and "models" in modelos:
            lista_nomes = [m.get("name") or m.get("model") for m in modelos["models"]]
        
        modelo_presente = any(MODELO in nome for nome in lista_nomes)
        return {
            "disponivel": True,
            "host": HOST,
            "modelo_configurado": MODELO,
            "modelo_presente": modelo_presente,
            "modelos_instalados": lista_nomes,
        }
    except Exception as e:
        logger.warning(f"LLM {PROVIDER} offline ou inacessível: {e}")
        return {
            "disponivel": False,
            "host": API_BASE_URL if PROVIDER == "groq" else HOST,
            "modelo_configurado": MODELO,
            "modelo_presente": False,
            "erro": str(e),
        }


def perguntar(pergunta: str, contexto: str = "") -> Dict[str, Any]:
    """
    Envia a pergunta do gestor e o contexto determinístico do ELISE
    para o provedor configurado, medindo a latência.
    """
    saudacao = resposta_rapida_conversacional(pergunta)
    if saudacao:
        return {
            "sucesso": True,
            "resposta": saudacao,
            "latencia_segundos": 0.01,
            "modelo": MODELO,
            "aviso": "Protótipo experimental: valide as sugestões antes de tomar qualquer decisão.",
        }

    inicio = time.time()

    try:
        mensagens = _montar_mensagens(pergunta, contexto)
        if PROVIDER == "groq":
            if not API_KEY:
                raise RuntimeError("ELISE_LLM_API_KEY não configurada")
            resposta = requests.post(
                _groq_url("chat/completions"),
                headers=_groq_headers(),
                json=_groq_payload(mensagens),
                timeout=TIMEOUT,
            )
            resposta.raise_for_status()
            texto_resposta = _groq_message_text(
                resposta.json()["choices"][0]["message"]
            )
        else:
            cliente = get_client()
            resposta = cliente.chat(
                model=MODELO,
                messages=mensagens,
                options=_opcoes_inferencia(contexto),
                keep_alive=KEEP_ALIVE,
            )
            texto_resposta = resposta.message.content if hasattr(resposta, "message") else resposta["message"]["content"]
        latencia = round(time.time() - inicio, 2)
        if not texto_resposta.strip():
            texto_resposta = RESPOSTA_VAZIA_CONTINGENCIA
        
        return {
            "sucesso": True,
            "resposta": texto_resposta,
            "latencia_segundos": latencia,
            "modelo": MODELO,
            "aviso": "Protótipo experimental: valide as sugestões antes de tomar qualquer decisão.",
        }
    except Exception as e:
        latencia = round(time.time() - inicio, 2)
        logger.error(f"Erro ao consultar o LLM {PROVIDER}: {e}")
        return {
            "sucesso": False,
            "resposta": (
                "Ops! No momento não consegui me conectar ao assistente do ELISE. "
                f"Verifique a configuração do provedor '{PROVIDER}' e do modelo '{MODELO}' e tente novamente."
            ),
            "erro": str(e),
            "latencia_segundos": latencia,
            "modelo": MODELO,
            "aviso": "Protótipo experimental (em modo de contingência).",
        }


def perguntar_stream(pergunta: str, contexto: str = "") -> Iterator[Dict[str, Any]]:
    """
    Executa a inferência em modo streaming, emitindo eventos
    incrementais ('chunk') e um evento final ('done' ou 'error').
    """
    saudacao = resposta_rapida_conversacional(pergunta)
    if saudacao:
        yield {"type": "chunk", "content": saudacao}
        yield {
            "type": "done",
            "sucesso": True,
            "resposta": saudacao,
            "latencia_segundos": 0.01,
            "modelo": MODELO,
            "aviso": "Protótipo experimental: valide as sugestões antes de tomar qualquer decisão.",
        }
        return

    inicio = time.time()
    partes = []
    raciocinio = []

    try:
        mensagens = _montar_mensagens(pergunta, contexto)
        if PROVIDER == "groq":
            if not API_KEY:
                raise RuntimeError("ELISE_LLM_API_KEY não configurada")
            resposta = requests.post(
                _groq_url("chat/completions"),
                headers=_groq_headers(),
                json=_groq_payload(mensagens, stream=True),
                timeout=TIMEOUT,
                stream=True,
            )
            resposta.raise_for_status()
            resposta.encoding = "utf-8"
            for linha in resposta.iter_lines(decode_unicode=False):
                if isinstance(linha, bytes):
                    linha = linha.decode("utf-8")
                if not linha or not linha.startswith("data:"):
                    continue
                dados = linha.removeprefix("data:").strip()
                if dados == "[DONE]":
                    break
                evento = json.loads(dados)
                delta = evento.get("choices", [{}])[0].get("delta", {})
                conteudo = delta.get("content", "")
                if delta.get("reasoning"):
                    raciocinio.append(delta["reasoning"])
                if conteudo:
                    partes.append(conteudo)
                    yield {"type": "chunk", "content": conteudo}
        else:
            cliente = get_client()
            stream = cliente.chat(
                model=MODELO,
                messages=mensagens,
                options=_opcoes_inferencia(contexto),
                keep_alive=KEEP_ALIVE,
                stream=True,
            )
            for evento in stream:
                conteudo = ""
                if hasattr(evento, "message") and getattr(evento.message, "content", None):
                    conteudo = evento.message.content
                elif isinstance(evento, dict):
                    conteudo = evento.get("message", {}).get("content", "")
                if conteudo:
                    partes.append(conteudo)
                    yield {"type": "chunk", "content": conteudo}

        latencia = round(time.time() - inicio, 2)
        texto_resposta = "".join(partes) or "".join(raciocinio)
        if not texto_resposta.strip():
            texto_resposta = RESPOSTA_VAZIA_CONTINGENCIA
        yield {
            "type": "done",
            "sucesso": bool(texto_resposta.strip()),
            "resposta": texto_resposta,
            "latencia_segundos": latencia,
            "modelo": MODELO,
            "aviso": "Protótipo experimental: valide as sugestões antes de tomar qualquer decisão.",
        }
    except Exception as e:
        latencia = round(time.time() - inicio, 2)
        logger.error(f"Erro no streaming do LLM {PROVIDER}: {e}")
        yield {
            "type": "done",
            "sucesso": False,
            "resposta": (
                "Ops! No momento não consegui me conectar ao assistente do ELISE. "
                f"Verifique a configuração do provedor '{PROVIDER}' e do modelo '{MODELO}' e tente novamente."
            ),
            "erro": str(e),
            "latencia_segundos": latencia,
            "modelo": MODELO,
            "aviso": "Protótipo experimental (em modo de contingência).",
        }

