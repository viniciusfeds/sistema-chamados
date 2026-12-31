"""Configurações do sistema, lidas de variáveis de ambiente (ou do arquivo .env)."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent.parent
VERSAO = (BASE_DIR / "VERSION").read_text().strip() if (BASE_DIR / "VERSION").exists() else "dev"


def _carregar_env():
    arq = BASE_DIR / ".env"
    if not arq.exists():
        return
    for linha in arq.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        k, v = linha.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_carregar_env()

DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{BASE_DIR / 'dados' / 'chamados.db'}")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
COOKIE_SEGURO = os.environ.get("COOKIE_SEGURO", "0") == "1"  # 1 em produção (HTTPS)
FUSO = ZoneInfo(os.environ.get("FUSO_HORARIO", "America/Sao_Paulo"))

# Nome do sistema (linha Nexus: Nexus FIT, Nexus Cond, Nexus Desk)
SISTEMA_NOME = os.environ.get("SISTEMA_NOME", "Nexus Desk")

EMPRESA_NOME = os.environ.get("EMPRESA_NOME", "TecnosIT")
EMPRESA_RODAPE = os.environ.get(
    "EMPRESA_RODAPE", "TecnosIT  ·  Soluções em Tecnologia  ·  (11) 96153-8947  ·  tecnosit.com.br")
EMPRESA_WHATSAPP = os.environ.get("EMPRESA_WHATSAPP", "(11) 96153-8947")
RESPONSAVEL_PADRAO = os.environ.get("RESPONSAVEL_PADRAO", "TecnosIT — Segurança Eletrônica")

DADOS_DIR = Path(os.environ.get("DADOS_DIR", BASE_DIR / "dados"))
ANEXOS_DIR = DADOS_DIR / "anexos"

# Alerta de chamado parado: horas sem nova ação (por prioridade)
# NF-e (produtos) na SEFAZ-SP
NFE_AMBIENTE = os.environ.get("NFE_AMBIENTE", "homologacao")     # desligado / homologacao / producao
NFE_SERIE = int(os.environ.get("NFE_SERIE", "2"))
NFE_PROXIMO_NUMERO = int(os.environ.get("NFE_PROXIMO_NUMERO", "1"))
NFE_CRT = os.environ.get("NFE_CRT", "1")                         # 1 Simples Nacional / 4 MEI
NFE_CSOSN_PADRAO = os.environ.get("NFE_CSOSN_PADRAO", "102")
NFE_CFOP_PADRAO = os.environ.get("NFE_CFOP_PADRAO", "5102")
NFE_NATUREZA = os.environ.get("NFE_NATUREZA", "Venda de mercadoria")
NFE_TRIBUTOS_PCT = float(os.environ.get("NFE_TRIBUTOS_PCT", "0"))  # % aproximado (Lei da Transparência); 0 = não informa
NFE_ENVIAR_EMAIL = os.environ.get("NFE_ENVIAR_EMAIL", "1") == "1"       # DANFE + XML por e-mail ao autorizar
NFE_ENVIAR_WHATSAPP = os.environ.get("NFE_ENVIAR_WHATSAPP", "0") == "1"  # link do DANFE por WhatsApp ao autorizar
NFE_SSL_VERIFICAR = os.environ.get("NFE_SSL_VERIFICAR", "1") == "1"   # conferir o certificado da SEFAZ (ICP-Brasil)
NFE_INFO = os.environ.get("NFE_INFO", "Documento emitido por ME ou EPP optante pelo Simples Nacional. "
                                      "Não gera direito a crédito fiscal de IPI.")

# SLA: relógio e metas padrão (horas: 1º atendimento / chegada / solução)
SLA_HORARIO = os.environ.get("SLA_HORARIO", "comercial")          # comercial / 24x7
SLA_EXPEDIENTE = os.environ.get("SLA_EXPEDIENTE", "08:00-18:00")  # segunda a sexta
SLA_SABADO = os.environ.get("SLA_SABADO", "")                    # ex.: 08:00-12:00 (vazio = não conta)
SLA_URGENTE = os.environ.get("SLA_URGENTE", "1/4/8")
SLA_ALTA = os.environ.get("SLA_ALTA", "2/8/24")
SLA_NORMAL = os.environ.get("SLA_NORMAL", "4/24/48")
SLA_BAIXA = os.environ.get("SLA_BAIXA", "8/48/96")
SLA_PAUSA_PENDENTE = os.environ.get("SLA_PAUSA_PENDENTE", "1") == "1"     # relógio para enquanto está Pendente
SLA_PAUSA_APROVACAO = os.environ.get("SLA_PAUSA_APROVACAO", "1") == "1"   # ... e enquanto aguarda aprovação do cliente
CUSTO_HORA_TECNICO = float(os.environ.get("CUSTO_HORA_TECNICO", "0"))      # R$ por hora de técnico (rentabilidade)
CUSTO_VISITA = float(os.environ.get("CUSTO_VISITA", "0"))                  # R$ de deslocamento por visita
HORAS_PADRAO_CHAMADO = float(os.environ.get("HORAS_PADRAO_CHAMADO", "1.5"))  # quando o chamado não informa as horas
REAJUSTE_AVISO_DIAS = int(os.environ.get("REAJUSTE_AVISO_DIAS", "45"))     # antecedência do aviso de reajuste
PESQUISA_SATISFACAO = os.environ.get("PESQUISA_SATISFACAO", "1") == "1"   # nota de 1 a 5 ao concluir o chamado

ALERTA_HORAS = {"urgente": int(os.environ.get("ALERTA_HORAS_URGENTE", "4")),
                "alta": int(os.environ.get("ALERTA_HORAS_ALTA", "12")),
                "normal": int(os.environ.get("ALERTA_HORAS_NORMAL", "48")),
                "baixa": int(os.environ.get("ALERTA_HORAS_BAIXA", "120"))}

# Inventário: chave das senhas dos equipamentos (se vazio, gera em dados/.chave_inventario)
INVENTARIO_CHAVE = os.environ.get("INVENTARIO_CHAVE", "").strip()

# Monitoramento dos equipamentos do inventário (teste de conexão TCP)
MONITOR_ATIVO = os.environ.get("MONITOR_ATIVO", "1") == "1"
MONITOR_INTERVALO_MIN = max(1, int(os.environ.get("MONITOR_INTERVALO_MIN", "5")))
MONITOR_FALHAS = max(1, int(os.environ.get("MONITOR_FALHAS", "2")))   # falhas seguidas para ficar offline
MONITOR_TIMEOUT = float(os.environ.get("MONITOR_TIMEOUT", "4"))
# Agente local (v1.7)
AGENTE_INTERVALO_SEG = int(os.environ.get("AGENTE_INTERVALO_SEG", "60"))   # ciclo de testes do agente
AGENTE_OFFLINE_MIN = int(os.environ.get("AGENTE_OFFLINE_MIN", "5"))        # sem notícias => agente offline
# Ocorrências (v1.5): chamado automático quando um equipamento monitorado cai
MONITOR_ABRIR_CHAMADO = os.environ.get("MONITOR_ABRIR_CHAMADO", "1") == "1"
MONITOR_PRIORIDADE = os.environ.get("MONITOR_PRIORIDADE", "alta")
MONITOR_AGRUPAR_MIN = int(os.environ.get("MONITOR_AGRUPAR_MIN", "15"))    # quedas na mesma unidade viram 1 chamado
MONITOR_REABRIR_MIN = int(os.environ.get("MONITOR_REABRIR_MIN", "30"))    # caiu de novo logo após voltar: mesma ocorrência
MONITOR_FECHAR_AO_VOLTAR = os.environ.get("MONITOR_FECHAR_AO_VOLTAR", "1") == "1"  # se ninguém mexeu no chamado
MONITOR_AVISAR_CLIENTE = os.environ.get("MONITOR_AVISAR_CLIENTE", "0") == "1"      # avisos normais ao cliente

# Fotos
FOTO_MAX_MB = int(os.environ.get("FOTO_MAX_MB", "15"))
FOTO_MAX_POR_ENVIO = int(os.environ.get("FOTO_MAX_POR_ENVIO", "6"))
EXIGIR_DUPLA_ETAPA = os.environ.get("EXIGIR_DUPLA_ETAPA", "nao")   # nao / admin / equipe
LIMITE_PUBLICO_DIA = int(os.environ.get("LIMITE_PUBLICO_DIA", "60"))  # teto diário de chamados pelo link público
# Sem resposta do solicitante em X dias, o chamado "Aguardando validação" é concluído sozinho (0 = nunca)
CHAMADO_VALIDACAO_DIAS = int(os.environ.get("CHAMADO_VALIDACAO_DIAS", "3"))

# Endereço público do sistema (usado nos links de WhatsApp/e-mail). Ex.: https://chamados.tecnosit.com.br
URL_PUBLICA = os.environ.get("URL_PUBLICA", "").rstrip("/")

# Aviso por e-mail de chamado aberto pelo link (opcional)
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORTA = int(os.environ.get("SMTP_PORTA", "587"))
SMTP_USUARIO = os.environ.get("SMTP_USUARIO", "")
SMTP_SENHA = os.environ.get("SMTP_SENHA", "")
SMTP_REMETENTE = os.environ.get("SMTP_REMETENTE", SMTP_USUARIO)
AVISO_EMAILS = [e.strip() for e in os.environ.get("AVISO_EMAILS", "").split(",") if e.strip()]

# WhatsApp — API oficial da Meta (Cloud API). Ver docs/WHATSAPP.md
# Faturamento (dados da empresa emitente, orçamentos e cobrança) — ajustáveis pela tela Configurações
EMPRESA_RAZAO = os.environ.get("EMPRESA_RAZAO", "TecnosIT Soluções em Tecnologia Ltda")
EMPRESA_CNPJ = os.environ.get("EMPRESA_CNPJ", "32.402.010/0001-40")
EMPRESA_IE = os.environ.get("EMPRESA_IE", "")
EMPRESA_IM = os.environ.get("EMPRESA_IM", "")
EMPRESA_LOGRADOURO = os.environ.get("EMPRESA_LOGRADOURO", "Av. Salgado Filho")
EMPRESA_NUMERO = os.environ.get("EMPRESA_NUMERO", "2120")
EMPRESA_COMPLEMENTO = os.environ.get("EMPRESA_COMPLEMENTO", "Sala 2112C")
EMPRESA_BAIRRO = os.environ.get("EMPRESA_BAIRRO", "Centro")
EMPRESA_CEP = os.environ.get("EMPRESA_CEP", "")
EMPRESA_MUNICIPIO = os.environ.get("EMPRESA_MUNICIPIO", "Guarulhos")
EMPRESA_UF = os.environ.get("EMPRESA_UF", "SP")
EMPRESA_IBGE = os.environ.get("EMPRESA_IBGE", "3518800")
EMPRESA_TELEFONE = os.environ.get("EMPRESA_TELEFONE", "(11) 9190-1336")
EMPRESA_EMAIL = os.environ.get("EMPRESA_EMAIL", "")
EMPRESA_SITE = os.environ.get("EMPRESA_SITE", "tecnosit.com.br")
ORC_NUMERO_INICIAL = int(os.environ.get("ORC_NUMERO_INICIAL", "1"))
ORC_VALIDADE_DIAS = int(os.environ.get("ORC_VALIDADE_DIAS", "15"))
ORC_IMPOSTO_SERVICOS_PCT = float(os.environ.get("ORC_IMPOSTO_SERVICOS_PCT", "0"))
ORC_IMPOSTO_PRODUTOS_PCT = float(os.environ.get("ORC_IMPOSTO_PRODUTOS_PCT", "0"))
ORC_MARGEM_PADRAO_PCT = float(os.environ.get("ORC_MARGEM_PADRAO_PCT", "30"))   # margem sobre o custo (sugestão)
ORC_CONDICOES = os.environ.get("ORC_CONDICOES", "50% na aprovação e 50% na entrega.")
ORC_GARANTIA = os.environ.get("ORC_GARANTIA", "90 dias para serviços; equipamentos conforme garantia do fabricante.")
ORC_OBSERVACOES = os.environ.get("ORC_OBSERVACOES", "")
FIN_PIX_CHAVE = os.environ.get("FIN_PIX_CHAVE", "")
FIN_DADOS_BANCARIOS = os.environ.get("FIN_DADOS_BANCARIOS", "")
FIN_MULTA_PCT = float(os.environ.get("FIN_MULTA_PCT", "2"))
FIN_JUROS_MES_PCT = float(os.environ.get("FIN_JUROS_MES_PCT", "1"))

# Banco Inter (boleto com PIX) — ajustável em Administração → Integração bancária
INTER_ATIVO = os.environ.get("INTER_ATIVO", "0") == "1"
INTER_AMBIENTE = os.environ.get("INTER_AMBIENTE", "producao")          # producao / sandbox
INTER_CLIENT_ID = os.environ.get("INTER_CLIENT_ID", "")
INTER_CLIENT_SECRET = os.environ.get("INTER_CLIENT_SECRET", "")
INTER_CONTA = os.environ.get("INTER_CONTA", "")                         # x-conta-corrente (opcional)
INTER_DIAS_AGENDA = int(os.environ.get("INTER_DIAS_AGENDA", "30"))      # dias após o vencimento até expirar
IA_ASSISTENTE = os.environ.get("IA_ASSISTENTE", "0") == "1"              # assistente por voz (Claude)
IA_CHAVE = os.environ.get("IA_CHAVE", "")                                  # chave da API da Anthropic
IA_MODELO = os.environ.get("IA_MODELO", "claude-sonnet-5-5")
PAGAR_AVISO_DIAS = int(os.environ.get("PAGAR_AVISO_DIAS", "5"))       # amarelo: vence em até N dias
SESSAO_INATIVIDADE_MIN = int(os.environ.get("SESSAO_INATIVIDADE_MIN", "60"))   # 0 = não encerra por inatividade
SESSAO_MAXIMA_HORAS = float(os.environ.get("SESSAO_MAXIMA_HORAS", "0"))     # 0 = sem limite total
DASH_ALIQUOTA_SIMPLES = float(os.environ.get("DASH_ALIQUOTA_SIMPLES", "0"))   # % para o imposto estimado no dashboard
COMPRAS_LIMITE_APROVACAO = float(os.environ.get("COMPRAS_LIMITE_APROVACAO", "300"))  # R$: até isso não precisa aprovar
COMPRAS_PRAZO_COTACAO = int(os.environ.get("COMPRAS_PRAZO_COTACAO", "3"))              # dias para responder
NFE_DIST = os.environ.get("NFE_DIST", "desligado")          # buscar NF-e de compra na SEFAZ: desligado/producao/homologacao
NFE_DIST_CIENCIA = os.environ.get("NFE_DIST_CIENCIA", "1") == "1"   # dar ciência sozinho para baixar o XML
PAGAR_INTER = os.environ.get("PAGAR_INTER", "0") == "1"                   # pagar contas (boleto/Pix) pelo Inter
PAGAR_INTER_LIMITE = float(os.environ.get("PAGAR_INTER_LIMITE", "5000"))   # R$ máximo por pagamento
FOLHA_PAGA_MES_SEGUINTE = os.environ.get("FOLHA_PAGA_MES_SEGUINTE", "1") == "1"   # dezembro é pago em janeiro
FOLHA_HE_MESES = os.environ.get("FOLHA_HE_MESES", "6")      # paga o banco de horas a cada N meses (0 = não paga)
FOLHA_HE_ADICIONAL = float(os.environ.get("FOLHA_HE_ADICIONAL", "50"))   # % sobre a hora normal
FOLHA_HE_DIVISOR = float(os.environ.get("FOLHA_HE_DIVISOR", "220"))      # horas/mês para achar o valor da hora
FOLHA_PIX_INTER = os.environ.get("FOLHA_PIX_INTER", "0") == "1"           # pagar funcionários por Pix pelo Inter
FOLHA_PIX_LIMITE = float(os.environ.get("FOLHA_PIX_LIMITE", "3000"))      # R$ máximo por Pix da folha
FOLHA_PIX_LIMITE_DIA = float(os.environ.get("FOLHA_PIX_LIMITE_DIA", "10000"))  # R$ máximo por dia
INTER_WEBHOOK_TOKEN = os.environ.get("INTER_WEBHOOK_TOKEN", "")
# Certificado do Inter direto por arquivo (alternativa ao envio pela tela). Caminho relativo à pasta do sistema.
INTER_CERT_ARQUIVO = os.environ.get("INTER_CERT_ARQUIVO", "")
INTER_CHAVE_ARQUIVO = os.environ.get("INTER_CHAVE_ARQUIVO", "")
# Certificado digital A1 da empresa (NF-e/NFS-e). O enviado pela tela (Configurações) tem prioridade.
CERT_A1_ARQUIVO = os.environ.get("CERT_A1_ARQUIVO", "")
CERT_A1_SENHA = os.environ.get("CERT_A1_SENHA", "")

# NFS-e Nacional (Sefin). Padrões tirados da NFS-e 80 da TecnosIT (Simples ME/EPP, Guarulhos).
NFSE_AMBIENTE = os.environ.get("NFSE_AMBIENTE", "homologacao")       # desligado / homologacao / producao
NFSE_SERIE = int(os.environ.get("NFSE_SERIE", "1"))                  # 1–49999 = sistema próprio (API)
NFSE_PROXIMO_DPS = int(os.environ.get("NFSE_PROXIMO_DPS", "1"))
NFSE_OPCAO_SIMPLES = os.environ.get("NFSE_OPCAO_SIMPLES", "3")       # 1 não optante / 2 MEI / 3 ME-EPP
NFSE_REGIME_APURACAO = os.environ.get("NFSE_REGIME_APURACAO", "1")   # 1 tudo pelo SN / 2 ISS fora / 3 tudo fora
NFSE_REGIME_ESPECIAL = os.environ.get("NFSE_REGIME_ESPECIAL", "0")
NFSE_TRIBUTOS_SN_PCT = float(os.environ.get("NFSE_TRIBUTOS_SN_PCT", "6"))   # % aproximado de tributos (Simples)
NFSE_ALIQUOTA_ISS = float(os.environ.get("NFSE_ALIQUOTA_ISS", "1.8"))      # % do ISS no Simples (faixa atual)
NFSE_TRIB_NAC_PADRAO = os.environ.get("NFSE_TRIB_NAC_PADRAO", "010701")
NFSE_TRIB_MUN_PADRAO = os.environ.get("NFSE_TRIB_MUN_PADRAO", "011")
NFSE_NBS_PADRAO = os.environ.get("NFSE_NBS_PADRAO", "115013000")
NFSE_COMPETENCIA_MINIMA = os.environ.get("NFSE_COMPETENCIA_MINIMA", "2026-11-01")  # Guarulhos: Simples no nacional
NFSE_LEIAUTE = os.environ.get("NFSE_LEIAUTE", "auto")              # auto / novo (NT 009) / atual
NFSE_ENVIAR_EMAIL = os.environ.get("NFSE_ENVIAR_EMAIL", "1") == "1"

WHATSAPP_MODO = os.environ.get("WHATSAPP_MODO", "meta")          # meta / n8n / desligado
N8N_URL_ENVIO = os.environ.get("N8N_URL_ENVIO", "")              # webhook do n8n que envia a mensagem
N8N_URL_ENTRADA = os.environ.get("N8N_URL_ENTRADA", "")          # (modo Meta) repassar mensagens recebidas ao n8n
N8N_TOKEN = os.environ.get("N8N_TOKEN", "")                      # segredo trocado entre Nexus e n8n
WHATSAPP_URA = os.environ.get("WHATSAPP_URA", "1").lower() in ("1", "true", "sim")
URA_SAUDACAO = os.environ.get("URA_SAUDACAO", "Olá{nome}! Aqui é o atendimento da {empresa}.")
URA_SEM_CADASTRO = os.environ.get("URA_SEM_CADASTRO", "abrir")   # abrir (vai para a triagem) / atendente
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_ID = os.environ.get("WHATSAPP_PHONE_ID", "")
WHATSAPP_API_VERSAO = os.environ.get("WHATSAPP_API_VERSAO", "v23.0")
WHATSAPP_IDIOMA = os.environ.get("WHATSAPP_IDIOMA", "pt_BR")
WHATSAPP_MODELO_ABERTO = os.environ.get("WHATSAPP_MODELO_ABERTO", "chamado_aberto")
WHATSAPP_MODELO_ATUALIZADO = os.environ.get("WHATSAPP_MODELO_ATUALIZADO", "chamado_atualizado")
WHATSAPP_MODELO_CONCLUIDO = os.environ.get("WHATSAPP_MODELO_CONCLUIDO", "chamado_concluido")
WHATSAPP_MODELO_ALERTA_OFF = os.environ.get("WHATSAPP_MODELO_ALERTA_OFF", "alerta_equipamento_offline")
WHATSAPP_MODELO_ALERTA_ON = os.environ.get("WHATSAPP_MODELO_ALERTA_ON", "alerta_equipamento_normalizado")
WHATSAPP_VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")   # webhook (opcional)
WHATSAPP_APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "")       # webhook (opcional)

if not SECRET_KEY:
    # Sem SECRET_KEY no .env: gera uma vez e guarda em dados/.secret_key,
    # para as sessões continuarem válidas depois de reiniciar (inclusive no Docker).
    import secrets
    _arq = Path(os.environ.get("DADOS_DIR", BASE_DIR / "dados")) / ".secret_key"
    try:
        _arq.parent.mkdir(parents=True, exist_ok=True)
        if not _arq.exists():
            _arq.write_text(secrets.token_hex(32))
            _arq.chmod(0o600)
        SECRET_KEY = _arq.read_text().strip()
    except OSError:
        SECRET_KEY = secrets.token_hex(32)
