 import os
import re
import json
import uuid
import io
import unicodedata
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

# =========================================================
# CONFIGURAÇÃO DA PÁGINA & ESTILO SAAS PROFISSIONAL
# =========================================================
st.set_page_config(
    page_title="RegulaCosmética | Tradutor INCI & Compliance ANVISA",
    page_icon="🧪",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# Estilização CSS Moderna para Software Profissional
st.markdown(
    """
    <style>
        /* Oculta menus padrão do Streamlit */
        [data-testid="stSidebar"] {display: none !important;}
        [data-testid="collapsedControl"] {display: none !important;}
        #MainMenu {visibility: hidden;}
        footer {visibility: hidden;}
        
        /* Tipografia e espaçamentos */
        .main-header {
            background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
            padding: 1.8rem 2rem;
            border-radius: 1rem;
            color: white;
            margin-bottom: 1.8rem;
            border: 1px solid rgba(255, 255, 255, 0.1);
            box-shadow: 0 4px 20px -2px rgba(0, 0, 0, 0.2);
        }
        
        .kpi-card {
            background-color: #ffffff;
            border: 1px solid #e2e8f0;
            border-radius: 0.75rem;
            padding: 1rem 1.25rem;
            box-shadow: 0 1px 3px 0 rgba(0, 0, 0, 0.05);
            transition: all 0.2s ease;
        }
        
        .kpi-card:hover {
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
        }
        
        /* Badges de Status */
        .badge {
            display: inline-block;
            padding: 0.25rem 0.6rem;
            border-radius: 9999px;
            font-size: 0.75rem;
            font-weight: 700;
            text-transform: uppercase;
        }
        .badge-success { background-color: #dcfce7; color: #15803d; }
        .badge-warning { background-color: #fef3c7; color: #b45309; }
        .badge-danger { background-color: #fee2e2; color: #b91c1c; }
        .badge-info { background-color: #e0f2fe; color: #0369a1; }
        
        /* Bloco de Código de Rotulagem */
        .label-output {
            background-color: #0f172a;
            color: #38bdf8;
            font-family: monospace;
            padding: 1.2rem;
            border-radius: 0.75rem;
            line-height: 1.6;
            border-left: 5px solid #38bdf8;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

# =========================================================
# CONFIGURAÇÕES DE INTEGRAÇÃO
# =========================================================
ENDPOINT_POWERBI = (
    "https://wabi-brazil-south-api.analysis.windows.net/"
    "public/reports/querydata?synchronous=true"
)
RESOURCE_KEY_POWERBI = "17503ee4-c6cd-4d1b-9381-65d8a36512ae"
DATASET_ID = "8f6a5ce3-dd3b-4529-aa4a-e77bbb6e0e68"
REPORT_ID = "f6d9dd77-7aae-4e47-913e-54624d5169a3"
MODEL_ID = 6282246
VISUAL_ID = "ca3280fdac5b00a888db"

COSING_URL = "https://webgate.ec.europa.eu/es/search-api/rest/search"
COSING_API_KEY_DEFAULT = "285a77fd-1257-4271-8507-f0c6b2961203"

URL_RDC_529 = (
    "https://anvisalegis.datalegis.net/action/ActionDatalegis.php"
    "?acao=abrirTextoAto"
    "&codTipo=&cod_menu=1696&cod_modulo=134"
    "&numeroAto=00000529&orgao=RDC%2FDC%2FANVISA%2FMS"
    "&tipo=RDC&valorAno=2021"
)

MODELO_IA = "gemini-2.5-flash"


def ler_config(nome, padrao=""):
    try:
        valor = st.secrets[nome]
        if valor:
            return str(valor).strip()
    except Exception:
        pass
    return os.getenv(nome, padrao).strip()


GEMINI_API_KEY = ler_config("GEMINI_API_KEY")
COSING_API_KEY = ler_config("COSING_API_KEY", COSING_API_KEY_DEFAULT)

# =========================================================
# SESSÃO E ESTADO
# =========================================================
if "resultado_consulta" not in st.session_state:
    st.session_state.resultado_consulta = None

if "resultado_ia" not in st.session_state:
    st.session_state.resultado_ia = None

if "erro_proibidos" not in st.session_state:
    st.session_state.erro_proibidos = None

if "input_texto" not in st.session_state:
    st.session_state.input_texto = ""


# =========================================================
# FUNÇÕES AUXILIARES E PARSERS
# =========================================================
def normalizar_texto(texto):
    if not texto:
        return ""
    texto = str(texto).strip().upper()
    texto = re.sub(r"\s+", " ", texto)
    return re.sub(r"\s*,\s*", ",", texto)


def normalizar_regulatorio(texto):
    texto = str(texto or "").replace("\xa0", " ").strip().upper()
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto)


def extrair_cas(texto):
    return set(re.findall(r"(?<!\d)\d{2,7}-\d{2}-\d(?!\d)", str(texto or "")))


def converter_data(valor):
    if not valor:
        return ""
    try:
        if isinstance(valor, (int, float)):
            data = datetime.fromtimestamp(valor / 1000, tz=timezone.utc)
            return data.strftime("%d/%m/%Y")
    except Exception:
        pass
    return str(valor)


# =========================================================
# RDC 529/2021 - ANVISA (SUBSTÂNCIAS PROIBIDAS)
# =========================================================
@st.cache_data(ttl=43200, show_spinner=False)
def carregar_lista_proibidos():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml",
    }
    resposta = requests.get(URL_RDC_529, headers=headers, timeout=45)
    resposta.raise_for_status()
    resposta.encoding = resposta.apparent_encoding or "utf-8"

    soup = BeautifulSoup(resposta.text, "html.parser")
    tabela = None
    for tab in soup.find_all("table"):
        txt = normalizar_regulatorio(tab.get_text(" ", strip=True))
        if "SUBSTANCIA" in txt and "CAS" in txt and "EC" in txt:
            tabela = tab
            break

    if not tabela:
        raise RuntimeError("Tabela da RDC 529 não localizada.")

    registros = []
    for tr in tabela.find_all("tr"):
        celulas = [
            td.get_text(" ", strip=True).replace("\xa0", " ").strip()
            for td in tr.find_all(["th", "td"], recursive=False)
        ]
        while celulas and not celulas[-1]:
            celulas.pop()

        if len(celulas) < 5:
            continue

        numero, numero_ue, substancia, cas, ec = celulas[:5]
        linha_norm = normalizar_regulatorio(" | ".join(celulas))

        if "SUBSTANCIA" in normalizar_regulatorio(substancia) and normalizar_regulatorio(cas) == "CAS":
            continue
        if "REDACOES ANTERIORES" in linha_norm or "EXCLUID" in linha_norm:
            continue

        registros.append(
            {
                "numero": numero,
                "numero_ue": numero_ue,
                "substancia": substancia,
                "cas": cas,
                "ec": ec,
                "cas_set": extrair_cas(cas),
                "texto_busca": normalizar_regulatorio(substancia),
            }
        )
    return registros


def consultar_proibido(ingrediente, cas="", lista_proibidos=None):
    if not lista_proibidos:
        return None
    ingrediente_norm = normalizar_regulatorio(ingrediente)
    cas_informados = extrair_cas(cas)

    if cas_informados:
        for item in lista_proibidos:
            if cas_informados.intersection(item["cas_set"]):
                return item

    if len(ingrediente_norm) >= 5:
        for item in lista_proibidos:
            if ingrediente_norm in item["texto_busca"]:
                return item
    return None


# =========================================================
# CONSULTA POWER BI ANVISA
# =========================================================
def criar_payload_powerbi(inci):
    inci_seguro = normalizar_texto(inci).replace("'", "''")

    def col(prop):
        return {
            "Column": {
                "Expression": {"SourceRef": {"Source": "p"}},
                "Property": prop,
            },
            "Name": f"Prod 1 a 5.{prop}",
        }

    return {
        "version": "1.0.0",
        "queries": [
            {
                "Query": {
                    "Commands": [
                        {
                            "SemanticQueryDataShapeCommand": {
                                "Query": {
                                    "Version": 2,
                                    "From": [{"Name": "p", "Entity": "Prod 1 a 5", "Type": 0}],
                                    "Select": [
                                        col("SITUAÇÃO ATUAL"),
                                        col("INCI NAME"),
                                        col("TRADUÇÃO ANVISA"),
                                        col("Nº CAS"),
                                        col("FIM DE VIGêNCIA"),
                                        col("INÍCIO DE VIGÊNCIA"),
                                    ],
                                    "Where": [
                                        {
                                            "Condition": {
                                                "Comparison": {
                                                    "ComparisonKind": 0,
                                                    "Left": {
                                                        "Column": {
                                                            "Expression": {"SourceRef": {"Source": "p"}},
                                                            "Property": "INCI NAME",
                                                        }
                                                    },
                                                    "Right": {"Literal": {"Value": f"'{inci_seguro}'"}},
                                                }
                                            }
                                        }
                                    ],
                                },
                                "Binding": {
                                    "DataReduction": {"DataVolume": 3, "Primary": {"Window": {"Count": 50}}},
                                    "Primary": {"Groupings": [{"Projections": [0, 1, 2, 3, 4, 5], "Subtotal": 1}]},
                                    "Version": 1,
                                },
                                "ExecutionMetricsKind": 1,
                            }
                        }
                    ]
                },
                "ApplicationContext": {
                    "DatasetId": DATASET_ID,
                    "Sources": [{"ReportId": REPORT_ID, "VisualId": VISUAL_ID}],
                },
            }
        ],
        "cancelQueries": [],
        "modelId": MODEL_ID,
    }


@st.cache_data(ttl=21600, show_spinner=False)
def consultar_inci_anvisa(inci):
    inci_norm = normalizar_texto(inci)
    if not inci_norm:
        return None

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": "https://app.powerbi.com",
        "ActivityId": str(uuid.uuid4()),
        "RequestId": str(uuid.uuid4()),
        "X-PowerBI-ResourceKey": RESOURCE_KEY_POWERBI,
    }

    try:
        res = requests.post(
            ENDPOINT_POWERBI,
            headers=headers,
            json=criar_payload_powerbi(inci_norm),
            timeout=15,
        )
        res.raise_for_status()
        dados = res.json()
        ds = dados["results"][0]["result"]["data"]["dsr"]["DS"][0]
        value_dicts = ds.get("ValueDicts", {})
        linhas = []
        for ph in ds.get("PH", []):
            linhas.extend(ph.get("DM0", []))

        if not linhas:
            return None

        schema = None
        anterior = []
        registro_decodificado = []

        for l in linhas:
            if l.get("S"):
                schema = l["S"]
            if not schema:
                continue
            val_iter = iter(l.get("C", []))
            r_mask = int(l.get("R", 0) or 0)
            linha_val = []
            for i, fld in enumerate(schema):
                bit = 1 << i
                if r_mask & bit:
                    val = anterior[i] if i < len(anterior) else None
                else:
                    try:
                        raw = next(val_iter)
                    except StopIteration:
                        raw = None
                    dn = fld.get("DN")
                    if dn and isinstance(raw, int) and dn in value_dicts and 0 <= raw < len(value_dicts[dn]):
                        val = value_dicts[dn][raw]
                    else:
                        val = raw
                linha_val.append(val)
            anterior = linha_val
            registro_decodificado = linha_val
            break

        if not registro_decodificado:
            return None

        while len(registro_decodificado) < 6:
            registro_decodificado.append(None)

        resultado = {
            "situacao": registro_decodificado[0] or "",
            "inci": registro_decodificado[1] or "",
            "traducao": registro_decodificado[2] or "",
            "cas": registro_decodificado[3] or "",
            "fim_vigencia": converter_data(registro_decodificado[4]),
            "inicio_vigencia": converter_data(registro_decodificado[5]),
        }

        if normalizar_texto(resultado["inci"]) != inci_norm:
            return None

        return resultado
    except Exception:
        return None


# =========================================================
# CONSULTA COSING (COMISSÃO EUROPEIA)
# =========================================================
@st.cache_data(ttl=21600, show_spinner=False)
def consultar_cosing(inci):
    inci_norm = normalizar_texto(inci)
    if not inci_norm or not COSING_API_KEY:
        return None

    params = {"apiKey": COSING_API_KEY, "text": "*", "pageSize": 50, "pageNumber": 1}
    query = {"bool": {"must": [{"term": {"inciName": inci_norm}}]}}
    files = {"query": ("blob", json.dumps(query), "application/json")}
    headers = {"Accept": "application/json, text/plain, */*", "Origin": "https://ec.europa.eu"}

    try:
        r = requests.post(COSING_URL, params=params, files=files, headers=headers, timeout=15)
        r.raise_for_status()
        data = r.json()
        for res in data.get("results", []):
            meta = res.get("metadata", {})
            inci_item = meta.get("inciName", [""])[0]
            if normalizar_texto(inci_item) == inci_norm:
                sub_id = meta.get("substanceId", [""])[0]
                return {
                    "inci": inci_item,
                    "cas": meta.get("casNo", [""])[0],
                    "ec": meta.get("ecNo", [""])[0],
                    "cosing_id": sub_id,
                    "descricao": meta.get("chemicalDescription", [""])[0],
                    "funcoes": meta.get("functionName", []) or [],
                    "url": f"https://ec.europa.eu/growth/tools-databases/cosing/details/{sub_id}" if sub_id else "",
                }
    except Exception:
        return None
    return None


# =========================================================
# PARSER INTELIGENTE DE INGREDIENTES
# =========================================================
def verificar_existencia(candidato):
    return bool(consultar_inci_anvisa(candidato) or consultar_cosing(candidato))


def separar_ingredientes_inteligente(linha):
    partes = [p.strip() for p in linha.split(",") if p.strip()]
    saida = []
    i = 0
    while i < len(partes):
        atual = partes[i]
        if verificar_existencia(atual):
            saida.append(atual)
            i += 1
            continue

        combinado = None
        salto = 1
        for tam in range(2, min(8, len(partes) - i + 1)):
            teste_sem_espaco = ",".join(partes[i : i + tam]).strip()
            if verificar_existencia(teste_sem_espaco):
                combinado = teste_sem_espaco
                salto = tam
                break
            teste_com_espaco = ", ".join(partes[i : i + tam]).strip()
            if verificar_existencia(teste_com_espaco):
                combinado = teste_com_espaco
                salto = tam
                break

        if combinado:
            saida.append(combinado)
            i += salto
        else:
            saida.append(atual)
            i += 1
    return saida


def extrair_lista_ingredientes(texto):
    blocos = re.split(r"[;\n]+", texto or "")
    brutos = []
    for b in blocos:
        if b.strip():
            brutos.extend(separar_ingredientes_inteligente(b.strip()))

    unicos = []
    vistos = set()
    for item in brutos:
        chave = normalizar_texto(item)
        if chave and chave not in vistos:
            vistos.add(chave)
            unicos.append(item.strip())
    return unicos


# =========================================================
# CONSULTA MULTITHREAD (PARALELA)
# =========================================================
def consultar_ingrediente_completo(ingrediente, lista_proibidos):
    anvisa = consultar_inci_anvisa(ingrediente)
    cosing = None
    if not anvisa:
        cosing = consultar_cosing(ingrediente)

    cas_ref = (anvisa.get("cas") if anvisa else "") or (cosing.get("cas") if cosing else "")
    proibido = consultar_proibido(ingrediente, cas_ref, lista_proibidos)

    return {
        "ingrediente": ingrediente,
        "anvisa": anvisa,
        "cosing": cosing,
        "proibido": proibido,
    }


def executar_consultas_em_paralelo(ingredientes, lista_proibidos):
    with ThreadPoolExecutor(max_workers=8) as executor:
        futuros = [
            executor.submit(consultar_ingrediente_completo, ing, lista_proibidos)
            for ing in ingredientes
        ]
        return [f.result() for f in futuros]


# =========================================================
# MOTOR IA - GEMINI
# =========================================================
def gerar_sugestoes_ia(itens_pendentes, api_key):
    client = genai.Client(api_key=api_key)
    dados_contexto = []
    for it in itens_pendentes:
        dados_contexto.append({
            "ingrediente": it["ingrediente"],
            "cosing_referencia": it.get("cosing"),
        })

    prompt = f"""
Você é um especialista em Assuntos Regulatórios Cosméticos (ANVISA - Brasil).
Traduza os nomes INCI abaixo para o Português brasileiro conforme diretrizes técnicas e RDC 646/2022.

REGRAS:
1. Estes ingredientes NÃO possuem tradução oficial no banco de dados da ANVISA.
2. Use o contexto do CosIng quando disponível para precisão fitoquímica/química.
3. Não invente termos. Mantenha nomes botânicos conforme padrão adotado pela ANVISA.
4. Responda ESTRITAMENTE em formato JSON puro, sem marcações markdown ```json.

Formato:
{{
  "resultados": [
    {{
      "ingrediente": "INCI ORIGINAL",
      "traducao_sugerida": "TRADUÇÃO TÉCNICA EM MAIÚSCULAS" ou null,
      "confianca": "alta|media|baixa",
      "justificativa": "Razão curta"
    }}
  ]
}}

ITENS:
{json.dumps(dados_contexto, ensure_ascii=False, indent=2)}
"""
    try:
        resp = client.models.generate_content(
            model=MODELO_IA,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        limpo = resp.text.strip().replace("```json", "").replace("```", "")
        dados = json.loads(limpo)
        return {normalizar_texto(r["ingrediente"]): r for r in dados.get("resultados", [])}
    except Exception as e:
        st.error(f"Falha ao gerar sugestões de IA: {e}")
        return {}


# =========================================================
# INTERFACE DO USUÁRIO (SAAS)
# =========================================================

# Cabeçalho Principal
st.markdown(
    """
    <div class="main-header">
        <div style="display: flex; justify-content: space-between; align-items: center;">
            <div>
                <h1 style="margin: 0; font-size: 1.8rem; font-weight: 800; letter-spacing: -0.02em;">
                    🧪 RegulaCosmética <span style="font-weight: 300; font-size: 1.2rem; opacity: 0.8;">| INCI Compliance Suite</span>
                </h1>
                <p style="margin: 0.3rem 0 0 0; opacity: 0.85; font-size: 0.9rem;">
                    Auditoria Regulatória de Fórmulas • Tradução RDC 646/2022 • Checagem de Proibidos RDC 529/2021
                </p>
            </div>
            <div>
                <span class="badge badge-info">ANVISA Power BI Live</span>
            </div>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

# Painel de Entrada de Fórmulas e Presets
col_input, col_presets = st.columns([3, 1])

with col_presets:
    st.markdown("##### ⚡ Fórmulas Prontas")
    if st.button("🧴 Sérum Anti-idade", use_container_width=True):
        st.session_state.input_texto = "AQUA, NIACINAMIDE, GLYCERIN, SODIUM HYALURONATE, 1,2-HEXANEDIOL, PHENOXYETHANOL, PARFUM"
        st.rerun()

    if st.button("🧼 Shampoo Micelar", use_container_width=True):
        st.session_state.input_texto = "AQUA, SODIUM LAURETH SULFATE, COCAMIDOPROPYL BETAINE, SODIUM CHLORIDE, CITRIC ACID, DISODIUM EDTA"
        st.rerun()

    if st.button("⚠️ Teste: Risco RDC 529", use_container_width=True):
        # Fórmula com BITHIONOL (substância proibida) para teste de alerta
        st.session_state.input_texto = "AQUA, GLYCERIN, BITHIONOL, CETEARYL ALCOHOL, PARFUM"
        st.rerun()

with col_input:
    texto_inci = st.text_area(
        "Insira a Composição Qualitativa (Lista INCI separada por vírgula):",
        value=st.session_state.input_texto,
        height=140,
        placeholder="Ex.: AQUA, GLYCERIN, CETEARYL ALCOHOL, 1,2-HEXANEDIOL, PARFUM...",
    )

btn_processar = st.button("🚀 Analisar Conformidade & Traduzir", type="primary", use_container_width=True)

# Lógica de Auditoria
if btn_processar:
    if not texto_inci.strip():
        st.warning("⚠️ Insira uma lista de ingredientes antes de iniciar a análise.")
    else:
        st.session_state.resultado_ia = None
        with st.status("Processando conformidade técnica...", expanded=True) as status:
            st.write("🔍 Higienizando e separando ingredientes (Nomenclatura Química)...")
            ingredientes_processados = extrair_lista_ingredientes(texto_inci)

            st.write("⚖️ Sincronizando tabela de substâncias restritas da RDC 529...")
            lista_proibidos = []
            try:
                lista_proibidos = carregar_lista_proibidos()
            except Exception as e:
                st.session_state.erro_proibidos = str(e)

            st.write(f"🌐 Auditando {len(ingredientes_processados)} substâncias na ANVISA e CosIng em tempo real...")
            resultados = executar_consultas_em_paralelo(ingredientes_processados, lista_proibidos)

            st.session_state.resultado_consulta = resultados
            status.update(label="Auditoria Concluída com Sucesso!", state="complete", expanded=False)

# =========================================================
# EXIBIÇÃO DE RESULTADOS & ABAS DO PRODUTO
# =========================================================
registros = st.session_state.resultado_consulta

if registros:
    total = len(registros)
    qtd_anvisa = sum(1 for i in registros if i.get("anvisa"))
    qtd_cosing = sum(1 for i in registros if not i.get("anvisa") and i.get("cosing"))
    qtd_sem_base = sum(1 for i in registros if not i.get("anvisa") and not i.get("cosing"))
    qtd_proibidos = sum(1 for i in registros if i.get("proibido"))

    # Score de Conformidade
    score = int((qtd_anvisa / total) * 100) if total > 0 else 0

    st.markdown("### 📊 Painel Geral de Conformidade")
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Score de Conformidade ANVISA", f"{score}%", help="Percentual de ingredientes com tradução oficial na base ANVISA.")
    k2.metric("Oficiais ANVISA", qtd_anvisa)
    k3.metric("Referência CosIng (UE)", qtd_cosing)
    k4.metric("🚨 Substâncias Proibidas", qtd_proibidos, delta_color="inverse")
    k5.metric("Sem Base Técnica", qtd_sem_base)

    st.write("")

    # ALERTA MÁXIMO DE INFRAÇÃO REGULATÓRIA
    if qtd_proibidos > 0:
        st.markdown(
            f"""
            <div style="background-color: #fee2e2; border-left: 6px solid #ef4444; padding: 1.2rem; border-radius: 0.5rem; margin-bottom: 1.5rem;">
                <h4 style="color: #991b1b; margin: 0 0 0.5rem 0; font-weight: bold;">
                    🚫 ALERTA CRÍTICO: {qtd_proibidos} Substância(s) Proibida(s) Encontrada(s)!
                </h4>
                <p style="color: #7f1d1d; margin: 0; font-size: 0.9rem;">
                    O produto formulado não atende aos requisitos do Anexo da RDC nº 529/2021 da ANVISA e está em desacordo sanitário.
                </p>
            </div>
            """,
            unsafe_allow_html=True,
        )

    # ABAS DA APLICAÇÃO
    tab_rotulo, tab_tabela, tab_export = st.tabs([
        "🏷️ Arte Final de Rotulagem (RDC 646)",
        "📋 Auditoria Item a Item",
        "📥 Dossiê & Exportação",
    ])

    # -----------------------------------------------------
    # ABA 1: GERADOR DE RÓTULO OFICIAL
    # -----------------------------------------------------
    with tab_rotulo:
        st.subheader("Texto Formatado para Embalagem / Arte Final")
        st.caption("Conforme RDC nº 646/2022, os cosméticos devem apresentar os ingredientes em língua portuguesa no rótulo.")

        # Verifica pendências para IA
        pendentes_ia = [it for it in registros if not it.get("anvisa")]

        if pendentes_ia and not st.session_state.resultado_ia:
            st.info(f"💡 Há **{len(pendentes_ia)}** substância(s) sem tradução oficial da ANVISA. Você pode acionar a IA para sugerir as nomenclaturas.")
            if st.button("🤖 Gerar Sugestões de Tradução via IA", type="secondary"):
                if not GEMINI_API_KEY:
                    st.error("Chave da API Gemini não configurada. Defina `GEMINI_API_KEY` nos secrets do Streamlit.")
                else:
                    with st.spinner("Analisando fitoquímica e nomenclatura via Gemini..."):
                        st.session_state.resultado_ia = gerar_sugestoes_ia(pendentes_ia, GEMINI_API_KEY)
                        st.rerun()

        mapa_ia = st.session_state.resultado_ia or {}

        # Montagem da lista final traduzida
        lista_portugues = []
        for r in registros:
            ing = r["ingrediente"]
            if r.get("anvisa") and r["anvisa"].get("traducao"):
                lista_portugues.append(r["anvisa"]["traducao"])
            elif normalizar_texto(ing) in mapa_ia and mapa_ia[normalizar_texto(ing)].get("traducao_sugerida"):
                lista_portugues.append(mapa_ia[normalizar_texto(ing)]["traducao_sugerida"])
            else:
                lista_portugues.append(f"[{ing}]*")

        texto_rotulo_portugues = ", ".join(lista_portugues)
        texto_rotulo_inci = ", ".join([r["ingrediente"] for r in registros])

        st.markdown("**Composição em Português:**")
        st.code(f"COMPOSIÇÃO: {texto_rotulo_portugues}.", language=None)

        st.markdown("**Composição INCI Original:**")
        st.code(f"INGREDIENTS: {texto_rotulo_inci}.", language=None)

        if any("[" in item for item in lista_portugues):
            st.caption("*(Itens entre colchetes não possuem tradução oficial confirmada no banco da ANVISA)*")

    # -----------------------------------------------------
    # ABA 2: TABELA DE AUDITORIA ITEM A ITEM
    # -----------------------------------------------------
    with tab_tabela:
        st.subheader("Auditoria Regulatória Detalhada")

        linhas_tabela = []
        for r in registros:
            ing = r["ingrediente"]
            anvisa = r.get("anvisa")
            cosing = r.get("cosing")
            proibido = r.get("proibido")
            ia_item = mapa_ia.get(normalizar_texto(ing), {})

            # Determina status
            if proibido:
                status_str = "🚨 PROIBIDO (RDC 529)"
            elif anvisa:
                status_str = "✅ OFICIAL ANVISA"
            elif cosing:
                status_str = "ℹ️ COSING (UE)"
            else:
                status_str = "⚠️ SEM BASE"

            # Tradução e fonte
            traducao_final = ""
            fonte = ""
            if anvisa and anvisa.get("traducao"):
                traducao_final = anvisa["traducao"]
                fonte = "ANVISA Oficial"
            elif ia_item.get("traducao_sugerida"):
                traducao_final = ia_item["traducao_sugerida"]
                fonte = f"IA ({ia_item.get('confianca', 'sugestão')})"
            else:
                traducao_final = "-"
                fonte = "Pendente"

            linhas_tabela.append({
                "INCI": ing,
                "Status Regulatório": status_str,
                "Tradução (PT-BR)": traducao_final,
                "Fonte da Nomenclatura": fonte,
                "Nº CAS": (anvisa.get("cas") if anvisa else "") or (cosing.get("cas") if cosing else "-"),
                "Vigência": anvisa.get("inicio_vigencia", "-") if anvisa else "-",
                "Risco RDC 529": "SIM (Restrito)" if proibido else "Não detectado",
            })

        df_auditoria = pd.DataFrame(linhas_tabela)
        st.dataframe(df_auditoria, use_container_width=True, hide_index=True)

    # -----------------------------------------------------
    # ABA 3: EXPORTAÇÃO DE DOSSIÊ
    # -----------------------------------------------------
    with tab_export:
        st.subheader("Exportar Relatório para Dossiê Técnico")
        st.write("Baixe a planilha estruturada de conformidade da fórmula para anexar ao histórico de desenvolvimento técnico ou SGAS.")

        buffer = io.BytesIO()
        df_auditoria.to_csv(buffer, index=False, sep=";", encoding="utf-8-sig")
        buffer.seek(0)

        st.download_button(
            label="📥 Baixar Laudo de Conformidade (.CSV)",
            data=buffer,
            file_name=f"laudo_conformidade_inci_{datetime.now().strftime('%Y%m%d_%H%M')}.csv",
            mime="text/csv",
            type="primary",
        )

# Rodapé Comercial
st.markdown("---")
st.markdown(
    """
    <div style="display: flex; justify-content: space-between; font-size: 0.8rem; color: #64748b;">
        <span>RegulaCosmética Suite • Desenvolvido para a Indústria Cosmética e Magistral</span>
        <span>Normativas: RDC nº 646/2022 • RDC nº 529/2021 (atualizada pela RDC 995/2025 e 1.030/2026)</span>
    </div>
    """,
    unsafe_allow_html=True,
)
