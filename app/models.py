import secrets
from datetime import date, datetime, time

from sqlalchemy import (JSON, Boolean, Column, Date, DateTime, ForeignKey, Integer, String, Table, Text,
                        Time, UniqueConstraint, func)
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from .db import Base

PAPEIS = {
    "admin": "Administrador",
    "tecnico": "Técnico",
    "gestor": "Gestor do cliente",
    "unidade": "Unidade",
    "funcionario": "Funcionário (só ponto)",
}

PRIORIDADES = {  # chave -> (rótulo, cor, ordem)
    "urgente": ("Urgente", "#B3261E", 0),
    "alta": ("Alta", "#D9480F", 1),
    "normal": ("Normal", "#5F6B7A", 2),
    "baixa": ("Baixa", "#8A94A3", 3),
}

# Status de cada ação (linha da tabela "Ações")
STATUS_ACAO = ["Concluído", "Em andamento", "Pendente", "Aguardando aprovação", "Agendado", "Aguardando",
               "Aguardando validação",
               "Validado pelo zelador"]
VALIDADO_LOCAL = "Validado pelo zelador"   # exige assinatura de quem recebeu o serviço, colhida no local
VALIDACAO = "Aguardando validação"   # ação que espera o solicitante confirmar que ficou resolvido


def novo_token(n=16):
    return secrets.token_urlsafe(n)


def nova_chave_agente():
    """Chave de ativação do agente local, ex.: NXA-7K2Q-M9PD-4XTB-H3WN (sem letras ambíguas)."""
    alfa = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "NXA-" + "-".join("".join(secrets.choice(alfa) for _ in range(4)) for _ in range(4))


class Cliente(Base):
    __tablename__ = "clientes"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120), unique=True)        # ex.: SkyFit Academia
    nome_curto: Mapped[str | None] = mapped_column(String(60), nullable=True)  # ex.: SkyFit (prefixo das unidades)
    slug_publico: Mapped[str] = mapped_column(String(80), unique=True, index=True, default=novo_token)
    abertura_publica: Mapped[bool] = mapped_column(Boolean, default=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    relatorio_token: Mapped[str | None] = mapped_column(String(48), nullable=True, unique=True, index=True)  # link público
    sla_horario: Mapped[str | None] = mapped_column(String(10), nullable=True)   # None = padrão / comercial / 24x7
    sla_metas: Mapped[dict | None] = mapped_column(JSON, nullable=True)          # {"urgente": [1, 4, 8], …} em horas
    chave_agente: Mapped[str | None] = mapped_column(String(40), nullable=True, unique=True,
                                                     default=nova_chave_agente)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    unidades = relationship("Unidade", back_populates="cliente", order_by="Unidade.nome")


class Unidade(Base):
    __tablename__ = "unidades"
    __table_args__ = (UniqueConstraint("cliente_id", "nome", name="uq_unidade_cliente_nome"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"), nullable=True, index=True)
    nome: Mapped[str] = mapped_column(String(120))
    ativa: Mapped[bool] = mapped_column(Boolean, default=True)
    cliente = relationship("Cliente", back_populates="unidades")
    chamados = relationship("Chamado", back_populates="unidade")

    @property
    def nome_curto(self):
        pref = (self.cliente.nome_curto if self.cliente and self.cliente.nome_curto else "").strip()
        if pref and self.nome.lower().startswith(pref.lower() + " "):
            return self.nome[len(pref) + 1:]
        return self.nome


# Módulos que o administrador pode liberar ou esconder para cada técnico (o Painel de chamados é sempre visível)
MODULOS_TECNICO = {
    "abrir": ("Abrir chamado", ("/chamados/novo",)),
    "relatorio": ("Relatório", ("/relatorio",)),
    "agenda": ("Agenda", ("/agenda",)),
    "preventivas": ("Preventivas", ("/preventivas",)),
    "inventario": ("Inventário e monitoramento", ("/inventario",)),
}


class Usuario(Base):
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    senha_hash: Mapped[str] = mapped_column(String(255))
    papel: Mapped[str] = mapped_column(String(20), default="tecnico")
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"), nullable=True)  # gestor
    unidade_id: Mapped[int | None] = mapped_column(ForeignKey("unidades.id"), nullable=True)  # unidade
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    telefone: Mapped[str | None] = mapped_column(String(20), nullable=True)        # WhatsApp (só dígitos, com 55)
    recebe_alertas: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)  # alertas de monitoramento
    so_atribuidos: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)  # técnico: só os seus chamados
    modulos: Mapped[list | None] = mapped_column(JSON, nullable=True)  # técnico: módulos liberados (None = todos)
    totp_segredo: Mapped[str | None] = mapped_column(Text, nullable=True)       # cifrado
    totp_ativo: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    totp_passo: Mapped[int | None] = mapped_column(Integer, nullable=True)      # último código usado (anti-repetição)
    recuperacao: Mapped[list | None] = mapped_column(JSON, nullable=True)       # hashes dos códigos de recuperação
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    unidade = relationship("Unidade")
    cliente = relationship("Cliente")

    @property
    def equipe(self):
        """True para quem é da TecnosIT (admin ou técnico): vê todos os clientes."""
        return self.papel in ("admin", "tecnico")

    def pode(self, modulo: str) -> bool:
        """Se o usuário enxerga o módulo. Só o técnico tem módulos configuráveis; os outros perfis seguem as regras fixas."""
        if self.papel != "tecnico" or self.modulos is None:
            return True
        return modulo in self.modulos

    @property
    def modulos_bloqueados(self):
        return [r for k, (r, _) in MODULOS_TECNICO.items() if not self.pode(k)]

    @property
    def restrito_atribuidos(self):
        """Técnico que só enxerga os chamados atribuídos a ele."""
        return self.papel == "tecnico" and bool(self.so_atribuidos)

    @property
    def cliente_escopo_id(self):
        """Cliente ao qual o usuário está restrito (None para a equipe)."""
        if self.papel == "gestor":
            return self.cliente_id
        if self.papel == "unidade" and self.unidade:
            return self.unidade.cliente_id
        return None

    @property
    def descricao_escopo(self):
        if self.papel == "gestor" and self.cliente:
            return self.cliente.nome
        if self.papel == "unidade" and self.unidade:
            return self.unidade.nome
        return ""


class Chamado(Base):
    __tablename__ = "chamados"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidades.id"))
    titulo: Mapped[str] = mapped_column(String(200))          # subtítulo laranja do PDF
    assunto: Mapped[str] = mapped_column(String(200))
    problema: Mapped[str] = mapped_column(Text)
    abertura: Mapped[date] = mapped_column(Date)
    abertura_hora: Mapped[time | None] = mapped_column(Time, nullable=True)   # vazio = hora em que foi registrado
    responsavel: Mapped[str | None] = mapped_column(String(160), nullable=True)
    diagnostico_titulo: Mapped[str | None] = mapped_column(String(120), nullable=True)
    diagnostico: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [[cabeçalho...], [linha...]]
    status_titulo: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status_texto: Mapped[str | None] = mapped_column(Text, nullable=True)  # caixa de status do PDF
    resumo: Mapped[str | None] = mapped_column(Text, nullable=True)        # "Situação atual" no relatório
    proximo: Mapped[str | None] = mapped_column(Text, nullable=True)       # "Próximos passos"
    cancelado: Mapped[bool] = mapped_column(Boolean, default=False)
    motivo_cancelamento: Mapped[str | None] = mapped_column(Text, nullable=True)
    # origem: "sistema" (aberto logado) ou "link" (página pública, sem login)
    origem: Mapped[str | None] = mapped_column(String(20), nullable=True, default="sistema")
    solicitante_nome: Mapped[str | None] = mapped_column(String(120), nullable=True)
    solicitante_contato: Mapped[str | None] = mapped_column(String(120), nullable=True)
    solicitante_email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    solicitante_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token_publico: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True,
                                                      default=lambda: novo_token(18))
    solicitante_aceita_whatsapp: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    prioridade: Mapped[str | None] = mapped_column(String(10), nullable=True, default="normal")
    tecnico_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    # SLA (UTC): gravados sozinhos em app/sla.py
    sla_atendimento_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sla_chegada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sla_solucao_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sla_chegada_lat: Mapped[float | None] = mapped_column(nullable=True)
    sla_chegada_lng: Mapped[float | None] = mapped_column(nullable=True)
    sla_expurgo: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)   # fora do indicador
    sla_expurgo_motivo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sla_pausas: Mapped[list | None] = mapped_column(JSON, nullable=True)   # [[início ISO, fim ISO ou None], ...] (UTC)
    horas_gastas: Mapped[float | None] = mapped_column(nullable=True)             # horas de técnico (rentabilidade)
    satisfacao_nota: Mapped[int | None] = mapped_column(Integer, nullable=True)      # 1 a 5, dada pelo solicitante
    satisfacao_obs: Mapped[str | None] = mapped_column(Text, nullable=True)
    satisfacao_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(),
                                                    onupdate=func.now())

    unidade = relationship("Unidade", back_populates="chamados")
    criado_por = relationship("Usuario", foreign_keys=[criado_por_id])
    tecnico = relationship("Usuario", foreign_keys=[tecnico_id])
    anexos = relationship("Anexo", back_populates="chamado", cascade="all, delete-orphan",
                          order_by="Anexo.id")
    mensagens = relationship("MensagemWhatsApp", back_populates="chamado", cascade="all, delete-orphan",
                             order_by="MensagemWhatsApp.id")
    envios = relationship("EnvioWhatsApp", back_populates="chamado", cascade="all, delete-orphan",
                          order_by="EnvioWhatsApp.id")
    acoes = relationship("Acao", back_populates="chamado", cascade="all, delete-orphan",
                         order_by="Acao.id")
    equipamentos = relationship("Equipamento", secondary="chamado_equipamentos", back_populates="chamados",
                                order_by="Equipamento.nome")
    tipos = relationship("TipoChamado", secondary="chamado_tipos", order_by="TipoChamado.ordem")

    @property
    def numero_fmt(self):
        return f"{self.numero:04d}"

    @property
    def cliente(self):
        return self.unidade.cliente if self.unidade else None

    @property
    def prioridade_ok(self):
        return self.prioridade if self.prioridade in PRIORIDADES else "normal"

    @property
    def ultima_movimentacao(self):
        """Momento da última ação registrada (pelo criado_em), para o alerta de chamado parado."""
        datas = [a.criado_em for a in self.acoes if a.criado_em]
        if self.criado_em:
            datas.append(self.criado_em)
        return max(datas) if datas else None

    @property
    def hora_abertura(self):
        """Hora de abertura: a informada pela equipe ou a do registro no sistema (se for no mesmo dia)."""
        if self.abertura_hora:
            return self.abertura_hora
        if self.criado_em and self.abertura:
            from datetime import timezone
            from . import config
            loc = self.criado_em.replace(tzinfo=timezone.utc).astimezone(config.FUSO)
            if loc.date() == self.abertura:
                return loc.time().replace(second=0, microsecond=0)
        return None

    @property
    def abertura_fmt(self):
        h = self.hora_abertura
        return self.abertura.strftime("%d/%m/%Y") + (h.strftime(" às %H:%M") if h else "") if self.abertura else ""

    @property
    def acoes_ordenadas(self):
        return sorted(self.acoes, key=lambda a: (a.data is None, a.data or date.max,
                                                  a.hora or time.min, a.id or 0))


class Acao(Base):
    __tablename__ = "acoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id", ondelete="CASCADE"))
    data: Mapped[date | None] = mapped_column(Date, nullable=True)
    hora: Mapped[time | None] = mapped_column(Time, nullable=True)
    quando_texto: Mapped[str | None] = mapped_column(String(60), nullable=True)  # ex.: "A agendar"
    descricao: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="Concluído")
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # validação no local (status "Validado pelo zelador")
    validador_nome: Mapped[str | None] = mapped_column(String(120), nullable=True)
    validador_funcao: Mapped[str | None] = mapped_column(String(60), nullable=True)
    validador_documento: Mapped[str | None] = mapped_column(String(30), nullable=True)
    validacao_assinatura: Mapped[str | None] = mapped_column(Text, nullable=True)     # PNG em data URL
    validacao_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    validacao_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    validacao_lat: Mapped[float | None] = mapped_column(nullable=True)
    validacao_lng: Mapped[float | None] = mapped_column(nullable=True)

    chamado = relationship("Chamado", back_populates="acoes")
    autor = relationship("Usuario")
    anexos = relationship("Anexo", back_populates="acao", order_by="Anexo.id")

    @property
    def validada_no_local(self):
        return bool(self.status == VALIDADO_LOCAL and self.validacao_assinatura)

    @property
    def validacao_mapa(self):
        if self.validacao_lat is None:
            return ""
        return f"https://www.google.com/maps?q={self.validacao_lat:.6f},{self.validacao_lng:.6f}"

    @property
    def quando(self):
        if self.data is None:
            return self.quando_texto or "A agendar"
        s = self.data.strftime("%d/%m/%Y")
        if self.hora:
            s += " · " + self.hora.strftime("%H:%M")
        return s


class Anexo(Base):
    """Foto anexada ao chamado (opcionalmente a uma ação). Arquivos ficam em dados/anexos/."""
    __tablename__ = "anexos"
    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id", ondelete="CASCADE"), index=True)
    acao_id: Mapped[int | None] = mapped_column(ForeignKey("acoes.id", ondelete="SET NULL"), nullable=True)
    arquivo: Mapped[str] = mapped_column(String(200))        # caminho relativo à pasta de anexos
    miniatura: Mapped[str] = mapped_column(String(200))
    nome_original: Mapped[str | None] = mapped_column(String(200), nullable=True)
    largura: Mapped[int | None] = mapped_column(Integer, nullable=True)
    altura: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    legenda: Mapped[str | None] = mapped_column(String(200), nullable=True)
    origem: Mapped[str | None] = mapped_column(String(20), nullable=True)   # equipe / unidade / link
    momento: Mapped[str | None] = mapped_column(String(8), nullable=True)   # antes / depois (do atendimento)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    chamado = relationship("Chamado", back_populates="anexos")
    acao = relationship("Acao", back_populates="anexos")
    autor = relationship("Usuario")


EVENTOS_AVISO = {
    "abertura": "Chamado aberto",
    "status": "Mudança de status",
    "conclusao": "Chamado concluído",
}


class BloqueioWhatsApp(Base):
    """Lista de bloqueio: números que não recebem nenhuma mensagem automática (avisos e respostas da URA)."""
    __tablename__ = "bloqueios_whatsapp"
    id: Mapped[int] = mapped_column(primary_key=True)
    telefone: Mapped[str] = mapped_column(String(20), unique=True)    # normalizado: 55 + DDD + número
    motivo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    criado_por = relationship("Usuario")


class GrupoWhatsApp(Base):
    """Grupo de WhatsApp de um cliente (ou de uma unidade) para mandar a mensagem do chamado pelo n8n."""
    __tablename__ = "grupos_whatsapp"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id", ondelete="CASCADE"), index=True)
    unidade_id: Mapped[int | None] = mapped_column(ForeignKey("unidades.id", ondelete="SET NULL"), nullable=True)
    nome: Mapped[str] = mapped_column(String(120))
    jid: Mapped[str] = mapped_column(String(80))                      # ex.: 120363025246125888@g.us
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente = relationship("Cliente", backref=backref("grupos_whatsapp", order_by="GrupoWhatsApp.nome",
                                                       cascade="all, delete-orphan"))
    unidade = relationship("Unidade")


class ContatoAviso(Base):
    """Quem recebe os avisos automáticos de WhatsApp de um cliente (todas as unidades) ou de uma unidade."""
    __tablename__ = "contatos_aviso"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int] = mapped_column(ForeignKey("clientes.id", ondelete="CASCADE"), index=True)
    unidade_id: Mapped[int | None] = mapped_column(ForeignKey("unidades.id", ondelete="CASCADE"), nullable=True)
    nome: Mapped[str] = mapped_column(String(120))
    telefone: Mapped[str] = mapped_column(String(20))       # só dígitos, com 55
    eventos: Mapped[list | None] = mapped_column(JSON, nullable=True)  # ["abertura","status","conclusao"]
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente = relationship("Cliente")
    unidade = relationship("Unidade")

    def recebe(self, evento):
        return self.ativo and evento in (self.eventos or list(EVENTOS_AVISO))


class EnvioWhatsApp(Base):
    """Histórico de cada mensagem automática enviada pela API oficial do WhatsApp."""
    __tablename__ = "envios_whatsapp"
    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id", ondelete="CASCADE"),
                                                   nullable=True, index=True)
    evento: Mapped[str] = mapped_column(String(20))
    destino_nome: Mapped[str | None] = mapped_column(String(120), nullable=True)
    telefone: Mapped[str] = mapped_column(String(80))                 # telefone ou id do grupo (…@g.us)
    modelo: Mapped[str] = mapped_column(String(80))
    parametros: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pendente")  # pendente/enviado/entregue/lido/falhou
    wamid: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    tentativas: Mapped[int] = mapped_column(Integer, default=0)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    atualizado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    chamado = relationship("Chamado", back_populates="envios")


# ------------------------------------------------------------------ inventário (v1.3)
TIPOS_EQUIPAMENTO = {
    "facial": "Leitor facial / Catraca",
    "acesso": "Controle de acesso",
    "dvr": "DVR / NVR",
    "camera": "Câmera",
    "alarme": "Central de alarme",
    "roteador": "Roteador / Modem",
    "switch": "Switch",
    "wifi": "Access point / Wi-Fi",
    "totem": "Totem",
    "computador": "Computador / Notebook",
    "impressora": "Impressora",
    "audio": "Áudio / Caixa de som",
    "firewall": "Firewall",
    "link": "Link de internet / ONU",
    "rack": "Rack / quadro de rede",
    "nobreak": "Nobreak / fonte",
    "agente": "Agente Nexus (monitoramento local)",
    "outro": "Outro",
}

chamado_equipamentos = Table(
    "chamado_equipamentos", Base.metadata,
    Column("chamado_id", ForeignKey("chamados.id", ondelete="CASCADE"), primary_key=True),
    Column("equipamento_id", ForeignKey("equipamentos.id", ondelete="CASCADE"), primary_key=True),
)


class Equipamento(Base):
    """Equipamento instalado numa unidade do cliente. Visível só para a equipe TecnosIT."""
    __tablename__ = "equipamentos"
    id: Mapped[int] = mapped_column(primary_key=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidades.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(20), default="outro")
    nome: Mapped[str] = mapped_column(String(120))                 # identificação: "Catraca 01", "DVR Recepção"
    marca: Mapped[str | None] = mapped_column(String(80), nullable=True)
    modelo: Mapped[str | None] = mapped_column(String(120), nullable=True)
    numero_serie: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True, index=True)
    ip_externo: Mapped[str | None] = mapped_column(String(255), nullable=True)  # IP público ou DDNS
    mac: Mapped[str | None] = mapped_column(String(17), nullable=True)
    porta: Mapped[str | None] = mapped_column(String(60), nullable=True)   # ex.: "80 / 554"
    local: Mapped[str | None] = mapped_column(String(120), nullable=True)  # onde está instalado
    usuario: Mapped[str | None] = mapped_column(String(120), nullable=True)
    senha_cifrada: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet (ver app/inventario.py)
    instalacao: Mapped[date | None] = mapped_column(Date, nullable=True)
    garantia_ate: Mapped[date | None] = mapped_column(Date, nullable=True)
    observacoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    # monitoramento (v1.4): teste de conexão TCP em endereço:porta a cada MONITOR_INTERVALO_MIN
    monitorar: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    monitor_porta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # externo/interno: testado pelo servidor · agente: testado pelo agente local da unidade ·
    # heartbeat: o próprio agente (online enquanto ele manda notícias)
    monitor_endereco: Mapped[str | None] = mapped_column(String(10), nullable=True, default="agente")
    monitor_status: Mapped[str | None] = mapped_column(String(12), nullable=True)   # online / offline / None
    monitor_desde: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # UTC, início do status atual
    monitor_ultima: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # UTC, último teste
    monitor_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    monitor_falhas: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    monitor_erro: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # topologia: em que equipamento este está ligado (porta e meio)
    conectado_a_id: Mapped[int | None] = mapped_column(ForeignKey("equipamentos.id", ondelete="SET NULL"), nullable=True,
                                                       index=True)
    conectado_porta: Mapped[str | None] = mapped_column(String(30), nullable=True)
    conexao_tipo: Mapped[str | None] = mapped_column(String(10), nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    unidade = relationship("Unidade")
    conectado_a = relationship("Equipamento", remote_side=[id], foreign_keys=[conectado_a_id], back_populates="ligados")
    ligados = relationship("Equipamento", foreign_keys=[conectado_a_id], back_populates="conectado_a",
                           order_by="Equipamento.nome")
    eventos_monitor = relationship("EventoMonitor", back_populates="equipamento", cascade="all, delete-orphan",
                                   order_by="EventoMonitor.id.desc()")
    chamados = relationship("Chamado", secondary="chamado_equipamentos", back_populates="equipamentos",
                            order_by="Chamado.numero.desc()")
    acessos = relationship("AcessoSenha", back_populates="equipamento", cascade="all, delete-orphan",
                           order_by="AcessoSenha.id.desc()")

    @property
    def tipo_rotulo(self):
        return TIPOS_EQUIPAMENTO.get(self.tipo, "Outro")

    @property
    def marca_modelo(self):
        return " ".join(x for x in (self.marca, self.modelo) if x) or ""

    @property
    def alvo_monitor(self):
        """(host, porta) testado no monitoramento, ou None se faltar dado. Pelo agente a porta é
        opcional (sem porta = ping)."""
        modo = self.monitor_endereco or "externo"
        if modo == "heartbeat":
            return ("agente", None)
        if modo == "agente":
            return (self.ip, self.monitor_porta) if self.ip else None
        host = self.ip if modo == "interno" else (self.ip_externo or None)
        return (host, self.monitor_porta) if host and self.monitor_porta else None

    @property
    def pelo_servidor(self):
        return (self.monitor_endereco or "externo") in ("externo", "interno")

    @property
    def alvo_texto(self):
        a = self.alvo_monitor
        if not a:
            return ""
        if self.monitor_endereco == "heartbeat":
            return "contato do agente"
        return f"{a[0]}:{a[1]}" if a[1] else f"ping {a[0]}"

    def sem_dados(self, agora_utc, limite_min):
        """Testado pelo agente, mas sem resultado recente (agente parado ou unidade sem internet)."""
        if not self.monitorar or self.monitor_endereco != "agente":
            return False
        return self.monitor_ultima is None or (agora_utc - self.monitor_ultima).total_seconds() > limite_min * 60

    @property
    def tem_senha(self):
        return bool(self.senha_cifrada)

    def situacao_garantia(self, hoje: date):
        """(chave, texto): None, 'vencida', 'vence' (até 30 dias) ou 'ok'."""
        if not self.garantia_ate:
            return None, ""
        dias = (self.garantia_ate - hoje).days
        if dias < 0:
            return "vencida", "Garantia vencida"
        if dias <= 30:
            return "vence", f"Vence em {dias} dia{'s' if dias != 1 else ''}" if dias else "Vence hoje"
        return "ok", "Na garantia"


class AcessoSenha(Base):
    """Registro de quem viu ou alterou a senha de um equipamento."""
    __tablename__ = "acessos_senha"
    id: Mapped[int] = mapped_column(primary_key=True)
    equipamento_id: Mapped[int] = mapped_column(ForeignKey("equipamentos.id", ondelete="CASCADE"), index=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    acao: Mapped[str] = mapped_column(String(20), default="ver")   # ver / alterar / remover
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    equipamento = relationship("Equipamento", back_populates="acessos")
    usuario = relationship("Usuario")


class EventoMonitor(Base):
    """Mudança de status do monitoramento (caiu / voltou)."""
    __tablename__ = "eventos_monitor"
    id: Mapped[int] = mapped_column(primary_key=True)
    equipamento_id: Mapped[int] = mapped_column(ForeignKey("equipamentos.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(12))          # online / offline
    detalhe: Mapped[str | None] = mapped_column(String(255), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime)    # UTC
    equipamento = relationship("Equipamento", back_populates="eventos_monitor")


# ------------------------------------------------------------------ tipos de chamado (v1.4)
chamado_tipos = Table(
    "chamado_tipos", Base.metadata,
    Column("chamado_id", ForeignKey("chamados.id", ondelete="CASCADE"), primary_key=True),
    Column("tipo_id", ForeignKey("tipos_chamado.id", ondelete="CASCADE"), primary_key=True),
)

TIPOS_CHAMADO_PADRAO = [
    ("CFTV", "#1F5FA8"), ("Controle de acesso", "#6A3FB5"), ("Rede / Internet", "#0E7C86"),
    ("Áudio e vídeo", "#B5651D"), ("Alarme", "#B3261E"), ("Manutenção preventiva", "#2E7D32"),
    ("Instalação", "#5F6B7A"), ("Suporte / Configuração", "#8A5300"),
]


class TipoChamado(Base):
    """Tag de classificação do chamado (CFTV, Controle de acesso...). Cadastrada pelo administrador."""
    __tablename__ = "tipos_chamado"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(60), unique=True)
    cor: Mapped[str] = mapped_column(String(7), default="#5F6B7A")
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    ordem: Mapped[int] = mapped_column(Integer, default=0)


# ------------------------------------------------------------------ ocorrências de monitoramento (v1.5)
STATUS_OCORRENCIA = {"aberta": "Offline", "normalizada": "Normalizada", "encerrada": "Encerrada"}


class Ocorrencia(Base):
    """Período em que um equipamento monitorado ficou offline. Gera chamado automático e alerta à equipe."""
    __tablename__ = "ocorrencias"
    id: Mapped[int] = mapped_column(primary_key=True)
    equipamento_id: Mapped[int] = mapped_column(ForeignKey("equipamentos.id", ondelete="CASCADE"), index=True)
    chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="aberta", index=True)   # aberta/normalizada/encerrada
    inicio: Mapped[datetime] = mapped_column(DateTime)                 # UTC
    fim: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    motivo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    quedas: Mapped[int] = mapped_column(Integer, default=1)            # quantas vezes caiu nesta ocorrência
    assumida_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    assumida_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)

    equipamento = relationship("Equipamento")
    chamado = relationship("Chamado")
    assumida_por = relationship("Usuario")

    @property
    def aberta(self):
        return self.status == "aberta"


class Configuracao(Base):
    """Ajustes feitos pela tela Administração → Configurações (sobrepõem o .env)."""
    __tablename__ = "configuracoes"
    chave: Mapped[str] = mapped_column(String(60), primary_key=True)
    valor: Mapped[str | None] = mapped_column(Text, nullable=True)
    atualizado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ------------------------------------------------------------------ agente local (v1.7)
class Agente(Base):
    """Agente instalado na rede de uma unidade: testa os equipamentos localmente e envia ao Nexus."""
    __tablename__ = "agentes"
    id: Mapped[int] = mapped_column(primary_key=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidades.id"), index=True)
    equipamento_id: Mapped[int | None] = mapped_column(ForeignKey("equipamentos.id", ondelete="SET NULL"),
                                                       nullable=True)
    nome: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    hostname: Mapped[str | None] = mapped_column(String(120), nullable=True)
    so: Mapped[str | None] = mapped_column(String(120), nullable=True)
    versao: Mapped[str | None] = mapped_column(String(20), nullable=True)
    ip_local: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip_publico: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ativado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ultimo_contato: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    unidade = relationship("Unidade")
    equipamento = relationship("Equipamento")
    logs = relationship("AgenteLog", back_populates="agente", cascade="all, delete-orphan",
                        order_by="AgenteLog.id.desc()")


class AgenteLog(Base):
    __tablename__ = "agentes_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    agente_id: Mapped[int] = mapped_column(ForeignKey("agentes.id", ondelete="CASCADE"), index=True)
    nivel: Mapped[str] = mapped_column(String(10), default="info")
    mensagem: Mapped[str] = mapped_column(String(500))
    quando: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # hora do agente (UTC)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    agente = relationship("Agente", back_populates="logs")


# ================================================================== faturamento
# Valores em CENTAVOS (int) para não ter erro de arredondamento.
TIPOS_ITEM = {"servico": "Serviço", "produto": "Produto"}
STATUS_ORCAMENTO = {  # chave -> (rótulo, cor)
    "rascunho": ("Rascunho", "#5F6B7A"),
    "enviado": ("Enviado", "#1F5FA8"),
    "aprovado": ("Aprovado", "#2E7D4F"),
    "recusado": ("Recusado", "#B3261E"),
    "faturado": ("Faturado", "#5B3A9E"),
    "cancelado": ("Cancelado", "#8A94A3"),
}
FORMAS_PAGAMENTO = {"pix": "PIX", "boleto": "Boleto", "transferencia": "Transferência", "dinheiro": "Dinheiro",
                    "cartao": "Cartão", "outro": "Outro"}


class ClienteFiscal(Base):
    """Dados de faturamento (quem recebe o orçamento, a cobrança e a nota). Um cliente pode ter vários
    (ex.: cada unidade de uma rede com CNPJ próprio)."""
    __tablename__ = "clientes_fiscais"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"), nullable=True, index=True)
    unidade_id: Mapped[int | None] = mapped_column(ForeignKey("unidades.id"), nullable=True)
    documento: Mapped[str] = mapped_column(String(14), default="", index=True)   # CNPJ ou CPF, só dígitos
    razao_social: Mapped[str] = mapped_column(String(160))
    nome_fantasia: Mapped[str | None] = mapped_column(String(160), nullable=True)
    ie: Mapped[str | None] = mapped_column(String(20), nullable=True)            # "" = não contribuinte
    im: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)        # vários separados por vírgula
    telefone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    contato: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cep: Mapped[str | None] = mapped_column(String(8), nullable=True)
    logradouro: Mapped[str | None] = mapped_column(String(160), nullable=True)
    numero: Mapped[str | None] = mapped_column(String(20), nullable=True)
    complemento: Mapped[str | None] = mapped_column(String(80), nullable=True)
    bairro: Mapped[str | None] = mapped_column(String(80), nullable=True)
    municipio: Mapped[str | None] = mapped_column(String(80), nullable=True)
    uf: Mapped[str | None] = mapped_column(String(2), nullable=True)
    ibge: Mapped[str | None] = mapped_column(String(7), nullable=True)
    retem_iss: Mapped[bool] = mapped_column(Boolean, default=False)   # tomador recolhe o ISS (NFS-e)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente = relationship("Cliente")
    unidade = relationship("Unidade")

    @property
    def pessoa_juridica(self):
        return len(self.documento or "") == 14

    @property
    def documento_fmt(self):
        d = self.documento or ""
        if len(d) == 14:
            return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
        if len(d) == 11:
            return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
        return d

    @property
    def nome(self):
        return self.nome_fantasia or self.razao_social

    @property
    def telefone_fmt(self):
        d = "".join(c for c in (self.telefone or "") if c.isdigit())
        if d.startswith("55") and len(d) in (12, 13):
            d = d[2:]
        if len(d) == 11:
            return f"({d[:2]}) {d[2:7]}-{d[7:]}"
        if len(d) == 10:
            return f"({d[:2]}) {d[2:6]}-{d[6:]}"
        return self.telefone or ""

    @property
    def endereco_fmt(self):
        partes = [", ".join(x for x in (self.logradouro, self.numero) if x), self.complemento, self.bairro,
                  " / ".join(x for x in (self.municipio, self.uf) if x)]
        txt = " — ".join(p for p in partes if p)
        if self.cep and len(self.cep) == 8:
            txt += f" — CEP {self.cep[:5]}-{self.cep[5:]}"
        return txt

    @property
    def endereco_completo(self):
        return bool(self.logradouro and self.numero and self.bairro and self.municipio and self.uf and self.ibge
                    and self.cep)


class ItemCatalogo(Base):
    """Produtos e serviços que a empresa vende, com os dados fiscais usados nas notas."""
    __tablename__ = "catalogo"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(10), default="servico")    # servico / produto
    codigo: Mapped[str | None] = mapped_column(String(40), nullable=True)
    descricao: Mapped[str] = mapped_column(String(250))
    unidade: Mapped[str] = mapped_column(String(6), default="UN")
    preco: Mapped[int] = mapped_column(Integer, default=0)              # centavos (venda)
    custo: Mapped[int | None] = mapped_column(Integer, nullable=True)   # centavos (compra) — nunca vai ao cliente
    margem: Mapped[float | None] = mapped_column(nullable=True)         # % sobre o custo
    # produto (NF-e)
    ncm: Mapped[str | None] = mapped_column(String(8), nullable=True)
    cfop: Mapped[str | None] = mapped_column(String(4), nullable=True)
    csosn: Mapped[str | None] = mapped_column(String(3), nullable=True)
    origem: Mapped[str | None] = mapped_column(String(1), nullable=True)
    cest: Mapped[str | None] = mapped_column(String(7), nullable=True)
    # serviço (NFS-e Nacional)
    ctribnac: Mapped[str | None] = mapped_column(String(6), nullable=True)   # código de tributação nacional
    ctribmun: Mapped[str | None] = mapped_column(String(3), nullable=True)   # código municipal (Guarulhos: 011…)
    nbs: Mapped[str | None] = mapped_column(String(9), nullable=True)
    aliquota_iss: Mapped[float | None] = mapped_column(nullable=True)
    estoque: Mapped[float | None] = mapped_column(nullable=True, default=0)       # saldo atual (produtos)
    estoque_minimo: Mapped[float | None] = mapped_column(nullable=True)           # avisa quando o saldo chega aqui
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)


class Orcamento(Base):
    __tablename__ = "orcamentos"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    cliente_fiscal_id: Mapped[int | None] = mapped_column(ForeignKey("clientes_fiscais.id"), nullable=True)
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"), nullable=True, index=True)
    unidade_id: Mapped[int | None] = mapped_column(ForeignKey("unidades.id"), nullable=True)
    chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id"), nullable=True)
    titulo: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(12), default="rascunho", index=True)
    emissao: Mapped[date] = mapped_column(Date)
    validade_dias: Mapped[int] = mapped_column(Integer, default=15)
    prazo_execucao: Mapped[str | None] = mapped_column(String(120), nullable=True)
    condicoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    garantia: Mapped[str | None] = mapped_column(Text, nullable=True)
    observacoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    desconto: Mapped[int] = mapped_column(Integer, default=0)                   # centavos, sobre o total
    imposto_servicos_pct: Mapped[float] = mapped_column(default=0)
    imposto_produtos_pct: Mapped[float | None] = mapped_column(nullable=True, default=0)
    token_publico: Mapped[str] = mapped_column(String(40), unique=True, default=lambda: novo_token(18))
    enviado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    respondido_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    respondido_por: Mapped[str | None] = mapped_column(String(120), nullable=True)
    resposta_obs: Mapped[str | None] = mapped_column(Text, nullable=True)
    resposta_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
    cliente_fiscal = relationship("ClienteFiscal")
    cliente = relationship("Cliente")
    unidade = relationship("Unidade")
    chamado = relationship("Chamado")
    criado_por = relationship("Usuario")
    itens = relationship("ItemOrcamento", back_populates="orcamento", order_by="ItemOrcamento.ordem",
                         cascade="all, delete-orphan")
    titulos = relationship("Titulo", back_populates="orcamento", order_by="Titulo.vencimento")

    @property
    def numero_fmt(self):
        return f"{self.numero:04d}"

    def _soma(self, tipo=None):
        return sum(i.total for i in self.itens if tipo is None or i.tipo == tipo)

    @property
    def total_servicos(self):
        return self._soma("servico")

    @property
    def total_produtos(self):
        return self._soma("produto")

    @property
    def impostos_servicos(self):
        return round(self.total_servicos * (self.imposto_servicos_pct or 0) / 100)

    @property
    def impostos_produtos(self):
        return round(self.total_produtos * (self.imposto_produtos_pct or 0) / 100)

    @property
    def impostos(self):
        return self.impostos_produtos + self.impostos_servicos

    @property
    def total(self):
        return max(0, self._soma() + self.impostos - (self.desconto or 0))

    @property
    def analise(self):
        """Uso interno (nunca no PDF): custo dos itens com custo informado e lucro bruto."""
        com = [i for i in self.itens if i.custo_unitario is not None]
        if not com:
            return None
        custo = sum(i.custo_total for i in com)
        venda = sum(i.total for i in com)
        lucro = venda - custo - (self.desconto or 0)
        return {"custo": custo, "venda": venda, "lucro": lucro, "itens": len(com), "sem_custo": len(self.itens) - len(com),
                "margem": round(100 * lucro / custo, 1) if custo else None}

    @property
    def valido_ate(self):
        from datetime import timedelta
        return self.emissao + timedelta(days=self.validade_dias or 0)

    def expirado(self, hoje):
        return self.status == "enviado" and hoje > self.valido_ate


class ItemOrcamento(Base):
    __tablename__ = "orcamento_itens"
    id: Mapped[int] = mapped_column(primary_key=True)
    orcamento_id: Mapped[int] = mapped_column(ForeignKey("orcamentos.id", ondelete="CASCADE"), index=True)
    catalogo_id: Mapped[int | None] = mapped_column(ForeignKey("catalogo.id", ondelete="SET NULL"), nullable=True)
    ordem: Mapped[int] = mapped_column(Integer, default=0)
    tipo: Mapped[str] = mapped_column(String(10), default="servico")
    descricao: Mapped[str] = mapped_column(Text)
    unidade: Mapped[str] = mapped_column(String(6), default="UN")
    quantidade: Mapped[float] = mapped_column(default=1)
    valor_unitario: Mapped[int] = mapped_column(Integer, default=0)   # centavos
    custo_unitario: Mapped[int | None] = mapped_column(Integer, nullable=True)  # interno: não sai no PDF
    margem: Mapped[float | None] = mapped_column(nullable=True)                  # % sobre o custo
    orcamento = relationship("Orcamento", back_populates="itens")
    catalogo = relationship("ItemCatalogo")

    @property
    def total(self):
        return round((self.quantidade or 0) * (self.valor_unitario or 0))

    @property
    def custo_total(self):
        return round((self.quantidade or 0) * (self.custo_unitario or 0)) if self.custo_unitario is not None else None


class Contrato(Base):
    """Cobrança recorrente (ex.: manutenção mensal): gera uma conta a receber por mês."""
    __tablename__ = "contratos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_fiscal_id: Mapped[int] = mapped_column(ForeignKey("clientes_fiscais.id"))
    catalogo_id: Mapped[int | None] = mapped_column(ForeignKey("catalogo.id", ondelete="SET NULL"), nullable=True)
    descricao: Mapped[str] = mapped_column(String(200))
    valor: Mapped[int] = mapped_column(Integer, default=0)            # centavos por mês
    dia_vencimento: Mapped[int] = mapped_column(Integer, default=10)
    inicio: Mapped[date] = mapped_column(Date)
    fim: Mapped[date | None] = mapped_column(Date, nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    observacoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # documento e assinatura eletrônica
    doc_texto: Mapped[str | None] = mapped_column(Text, nullable=True)
    doc_status: Mapped[str | None] = mapped_column(String(12), nullable=True)   # rascunho/aguardando/assinado/cancelado
    doc_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)     # SHA-256 do texto enviado
    doc_codigo: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)  # código de verificação
    doc_enviado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    doc_concluido_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    emite_nf: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)   # False = só recibo
    reajuste_indice: Mapped[str | None] = mapped_column(String(10), nullable=True, default="ipca")   # ipca/igpm/manual/nenhum
    reajuste_base: Mapped[date | None] = mapped_column(Date, nullable=True)     # aniversário do último reajuste
    reajustes: Mapped[list | None] = mapped_column(JSON, nullable=True)          # [{data, de, para, pct, indice}]
    # informações complementares da NFS-e (vão em cada nota do contrato)
    nfse_doc_tecnico: Mapped[str | None] = mapped_column(String(40), nullable=True)      # ART/RRT/TRT
    nfse_doc_referencia: Mapped[str | None] = mapped_column(String(255), nullable=True)
    nfse_info: Mapped[str | None] = mapped_column(Text, nullable=True)                    # xInfComp
    nfse_pedido: Mapped[str | None] = mapped_column(String(60), nullable=True)            # pedido / OC / OS (B2B)
    nfse_itens_pedido: Mapped[str | None] = mapped_column(Text, nullable=True)            # um por linha
    cliente_fiscal = relationship("ClienteFiscal")
    catalogo = relationship("ItemCatalogo")
    titulos = relationship("Titulo", back_populates="contrato")

    @property
    def precisa_nf(self):
        return self.emite_nf is not False
    assinaturas = relationship("Assinatura", back_populates="contrato", order_by="Assinatura.ordem",
                               cascade="all, delete-orphan")


class Titulo(Base):
    """Conta a receber (uma parcela)."""
    __tablename__ = "titulos"
    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_fiscal_id: Mapped[int | None] = mapped_column(ForeignKey("clientes_fiscais.id"), nullable=True, index=True)
    orcamento_id: Mapped[int | None] = mapped_column(ForeignKey("orcamentos.id", ondelete="SET NULL"), nullable=True)
    contrato_id: Mapped[int | None] = mapped_column(ForeignKey("contratos.id", ondelete="SET NULL"), nullable=True)
    competencia: Mapped[str | None] = mapped_column(String(7), nullable=True)   # "2026-11" (contratos)
    descricao: Mapped[str] = mapped_column(String(200))
    parcela: Mapped[int] = mapped_column(Integer, default=1)
    total_parcelas: Mapped[int] = mapped_column(Integer, default=1)
    valor: Mapped[int] = mapped_column(Integer)                       # centavos
    vencimento: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(10), default="aberto", index=True)   # aberto / pago / cancelado
    pago_em: Mapped[date | None] = mapped_column(Date, nullable=True)
    valor_pago: Mapped[int | None] = mapped_column(Integer, nullable=True)
    forma: Mapped[str | None] = mapped_column(String(15), nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # boleto com PIX (Banco Inter)
    token_publico: Mapped[str | None] = mapped_column(String(40), nullable=True, unique=True)
    inter_codigo: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)  # codigoSolicitacao
    inter_situacao: Mapped[str | None] = mapped_column(String(20), nullable=True)
    nosso_numero: Mapped[str | None] = mapped_column(String(20), nullable=True)
    linha_digitavel: Mapped[str | None] = mapped_column(String(60), nullable=True)
    codigo_barras: Mapped[str | None] = mapped_column(String(50), nullable=True)
    pix_copia_cola: Mapped[str | None] = mapped_column(Text, nullable=True)
    inter_erro: Mapped[str | None] = mapped_column(String(500), nullable=True)
    inter_atualizado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cliente_fiscal = relationship("ClienteFiscal")
    orcamento = relationship("Orcamento", back_populates="titulos")
    contrato = relationship("Contrato", back_populates="titulos")

    @property
    def boleto_ativo(self):
        """Tem boleto emitido no Inter que ainda pode ser pago."""
        return bool(self.inter_codigo) and self.inter_situacao in ("EM_PROCESSAMENTO", "A_RECEBER", "ATRASADO")

    @property
    def linha_digitavel_fmt(self):
        d = self.linha_digitavel or ""
        if len(d) != 47:
            return d
        return f"{d[:5]}.{d[5:10]} {d[10:15]}.{d[15:21]} {d[21:26]}.{d[26:32]} {d[32]} {d[33:]}"

    @property
    def parcela_fmt(self):
        return f"{self.parcela}/{self.total_parcelas}" if self.total_parcelas > 1 else "única"

    def situacao(self, hoje):
        if self.status != "aberto":
            return self.status
        return "vencido" if self.vencimento < hoje else "aberto"

    def dias_atraso(self, hoje):
        return max(0, (hoje - self.vencimento).days) if self.status == "aberto" else 0


PAPEIS_ASSINATURA = {"contratante": "Contratante", "contratada": "Contratada", "testemunha": "Testemunha"}


class ModeloContrato(Base):
    __tablename__ = "modelos_contrato"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    texto: Mapped[str] = mapped_column(Text)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)


class Assinatura(Base):
    """Quem assina o documento do contrato e as evidências da assinatura eletrônica."""
    __tablename__ = "assinaturas"
    id: Mapped[int] = mapped_column(primary_key=True)
    contrato_id: Mapped[int] = mapped_column(ForeignKey("contratos.id", ondelete="CASCADE"), index=True)
    ordem: Mapped[int] = mapped_column(Integer, default=0)
    papel: Mapped[str] = mapped_column(String(12), default="contratante")
    nome: Mapped[str] = mapped_column(String(160))
    email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    telefone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cpf: Mapped[str | None] = mapped_column(String(11), nullable=True)
    token: Mapped[str] = mapped_column(String(40), unique=True, default=lambda: novo_token(20))
    status: Mapped[str] = mapped_column(String(10), default="pendente")      # pendente / assinado / recusado
    assinado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # UTC
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    navegador: Mapped[str | None] = mapped_column(String(300), nullable=True)
    imagem: Mapped[str | None] = mapped_column(Text, nullable=True)        # rubrica desenhada (data:image/png)
    hash_assinado: Mapped[str | None] = mapped_column(String(64), nullable=True)
    motivo: Mapped[str | None] = mapped_column(Text, nullable=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)  # contratada (equipe)
    contrato = relationship("Contrato", back_populates="assinaturas")

    @property
    def cpf_fmt(self):
        d = self.cpf or ""
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if len(d) == 11 else d

    @property
    def cpf_mascarado(self):
        d = self.cpf or ""
        return f"***.{d[3:6]}.{d[6:9]}-**" if len(d) == 11 else ""


FREQUENCIAS = {  # chave -> (rótulo, meses, dias)
    "semanal": ("Semanal", 0, 7), "quinzenal": ("Quinzenal", 0, 14), "mensal": ("Mensal", 1, 0),
    "bimestral": ("Bimestral", 2, 0), "trimestral": ("Trimestral", 3, 0), "quadrimestral": ("Quadrimestral", 4, 0),
    "semestral": ("Semestral", 6, 0), "anual": ("Anual", 12, 0),
}


class PlanoPreventiva(Base):
    """Manutenção preventiva recorrente de uma unidade: abre o chamado agendado sozinho."""
    __tablename__ = "planos_preventiva"
    id: Mapped[int] = mapped_column(primary_key=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidades.id"), index=True)
    contrato_id: Mapped[int | None] = mapped_column(ForeignKey("contratos.id", ondelete="SET NULL"), nullable=True)
    titulo: Mapped[str] = mapped_column(String(160))
    checklist: Mapped[str | None] = mapped_column(Text, nullable=True)      # um item por linha
    observacoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    frequencia: Mapped[str] = mapped_column(String(15), default="mensal")
    proxima_data: Mapped[date] = mapped_column(Date)
    hora: Mapped[time | None] = mapped_column(Time, nullable=True)
    antecedencia_dias: Mapped[int] = mapped_column(Integer, default=3)       # abre o chamado X dias antes
    tecnico_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    prioridade: Mapped[str] = mapped_column(String(10), default="normal")
    avisar_cliente: Mapped[bool] = mapped_column(Boolean, default=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    ultimo_chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id", ondelete="SET NULL"), nullable=True)
    ultima_geracao: Mapped[date | None] = mapped_column(Date, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    unidade = relationship("Unidade")
    tecnico = relationship("Usuario")
    contrato = relationship("Contrato")
    ultimo_chamado = relationship("Chamado")

    @property
    def frequencia_rotulo(self):
        return FREQUENCIAS.get(self.frequencia, (self.frequencia,))[0]

    @property
    def itens_checklist(self):
        return [x.strip(" -•☐\t") for x in (self.checklist or "").splitlines() if x.strip(" -•☐\t")]


# ====================================================================== RH — registro de ponto
DIAS_SEMANA = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
JORNADA_PADRAO = [480, 480, 480, 480, 480, 240, 0]          # 44 h semanais (minutos por dia, seg..dom)
TIPOS_AJUSTE = {
    "marcacao": "Incluir marcação esquecida",
    "abono": "Abono (atestado, falta justificada)",
    "desconsiderar": "Desconsiderar marcação",
}
STATUS_AJUSTE = {"pendente": "Pendente", "aprovado": "Aprovado", "recusado": "Recusado"}


class Funcionario(Base):
    __tablename__ = "rh_funcionarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    cpf: Mapped[str | None] = mapped_column(String(11), nullable=True)
    pis: Mapped[str | None] = mapped_column(String(11), nullable=True)
    cargo: Mapped[str | None] = mapped_column(String(80), nullable=True)
    admissao: Mapped[date | None] = mapped_column(Date, nullable=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True, unique=True)
    jornada: Mapped[list | None] = mapped_column(JSON, nullable=True)        # minutos previstos seg..dom
    tolerancia_min: Mapped[int] = mapped_column(Integer, default=10)          # CLT art. 58 §1º
    banco_inicio: Mapped[date | None] = mapped_column(Date, nullable=True)    # início da contagem do banco
    banco_saldo_inicial: Mapped[int] = mapped_column(Integer, default=0)      # minutos
    exige_local: Mapped[bool] = mapped_column(Boolean, default=True)         # sinaliza batida fora dos locais
    salario: Mapped[int | None] = mapped_column(Integer, nullable=True)       # centavos por mês (folha)
    hora_entrada: Mapped[time | None] = mapped_column(Time, nullable=True)   # para contar atrasos (benefícios)
    dia_pagamento: Mapped[int | None] = mapped_column(Integer, nullable=True, default=10)
    pix_tipo: Mapped[str | None] = mapped_column(String(10), nullable=True)  # cpf / cnpj / telefone / email / aleatoria
    pix_chave: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    usuario = relationship("Usuario", backref=backref("funcionario_rh", uselist=False))

    @property
    def jornada_ok(self):
        j = list(self.jornada or JORNADA_PADRAO)
        return (j + [0] * 7)[:7]

    @property
    def cpf_fmt(self):
        c = self.cpf or ""
        return f"{c[:3]}.{c[3:6]}.{c[6:9]}-{c[9:]}" if len(c) == 11 else c

    @property
    def carga_semanal(self):
        return sum(self.jornada_ok)


class LocalPonto(Base):
    """Locais onde a batida é considerada 'no local' (sede, unidades de clientes)."""
    __tablename__ = "rh_locais"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(120))
    latitude: Mapped[float] = mapped_column()
    longitude: Mapped[float] = mapped_column()
    raio_m: Mapped[int] = mapped_column(Integer, default=200)
    unidade_id: Mapped[int | None] = mapped_column(ForeignKey("unidades.id"), nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    unidade = relationship("Unidade")


class Marcacao(Base):
    __tablename__ = "rh_marcacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    nsr: Mapped[int] = mapped_column(Integer, unique=True, index=True)        # número sequencial do registro
    funcionario_id: Mapped[int] = mapped_column(ForeignKey("rh_funcionarios.id"), index=True)
    momento: Mapped[datetime] = mapped_column(DateTime, index=True)           # horário do servidor (local)
    origem: Mapped[str] = mapped_column(String(12), default="registro")       # registro / ajuste / admin
    latitude: Mapped[float | None] = mapped_column(nullable=True)
    longitude: Mapped[float | None] = mapped_column(nullable=True)
    precisao_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    local_id: Mapped[int | None] = mapped_column(ForeignKey("rh_locais.id"), nullable=True)
    distancia_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fora_local: Mapped[bool] = mapped_column(Boolean, default=False)
    sem_localizacao: Mapped[bool] = mapped_column(Boolean, default=False)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agente: Mapped[str | None] = mapped_column(String(250), nullable=True)
    desconsiderada: Mapped[bool] = mapped_column(Boolean, default=False)
    hash: Mapped[str | None] = mapped_column(String(64), nullable=True)       # encadeado com a marcação anterior
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    funcionario = relationship("Funcionario")
    local = relationship("LocalPonto")

    @property
    def mapa(self):
        if self.latitude is None:
            return ""
        return f"https://www.google.com/maps?q={self.latitude:.6f},{self.longitude:.6f}"


class AjustePonto(Base):
    __tablename__ = "rh_ajustes"
    id: Mapped[int] = mapped_column(primary_key=True)
    funcionario_id: Mapped[int] = mapped_column(ForeignKey("rh_funcionarios.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(15))
    data: Mapped[date] = mapped_column(Date)
    hora: Mapped[time | None] = mapped_column(Time, nullable=True)            # marcação a incluir
    minutos: Mapped[int | None] = mapped_column(Integer, nullable=True)       # abono parcial (None = dia todo)
    marcacao_id: Mapped[int | None] = mapped_column(ForeignKey("rh_marcacoes.id"), nullable=True)
    motivo: Mapped[str] = mapped_column(Text)
    anexo: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="pendente")
    resposta: Mapped[str | None] = mapped_column(Text, nullable=True)
    solicitado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    decidido_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    decidido_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    funcionario = relationship("Funcionario")
    marcacao = relationship("Marcacao", foreign_keys=[marcacao_id])
    decidido_por = relationship("Usuario", foreign_keys=[decidido_por_id])

    @property
    def tipo_rotulo(self):
        return TIPOS_AJUSTE.get(self.tipo, self.tipo)


class Feriado(Base):
    __tablename__ = "rh_feriados"
    id: Mapped[int] = mapped_column(primary_key=True)
    data: Mapped[date] = mapped_column(Date, unique=True)
    nome: Mapped[str] = mapped_column(String(120))


class LancamentoBanco(Base):
    """Lançamento manual no banco de horas (folga compensada, horas pagas, saldo anterior)."""
    __tablename__ = "rh_banco"
    id: Mapped[int] = mapped_column(primary_key=True)
    funcionario_id: Mapped[int] = mapped_column(ForeignKey("rh_funcionarios.id"), index=True)
    data: Mapped[date] = mapped_column(Date)
    minutos: Mapped[int] = mapped_column(Integer)                             # + crédito / − débito
    descricao: Mapped[str] = mapped_column(String(200))
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class EspelhoPonto(Base):
    """Fechamento mensal: o funcionário confere e assina o espelho."""
    __tablename__ = "rh_espelhos"
    __table_args__ = (UniqueConstraint("funcionario_id", "mes"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    funcionario_id: Mapped[int] = mapped_column(ForeignKey("rh_funcionarios.id"), index=True)
    mes: Mapped[str] = mapped_column(String(7))                               # AAAA-MM
    resumo: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    hash: Mapped[str] = mapped_column(String(64))
    fechado_em: Mapped[datetime] = mapped_column(DateTime)
    fechado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    assinado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    assinado_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    assinado_agente: Mapped[str | None] = mapped_column(String(250), nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)       # ressalva do funcionário
    funcionario = relationship("Funcionario")


# ====================================================================== contas a pagar
CATEGORIAS_DESPESA = ["Internet / link", "Licença de software", "Nuvem / armazenamento", "Monitoramento / plataforma",
                      "Telefonia / chip", "Material e equipamentos", "Serviço terceirizado", "Aluguel",
                      "Folha / pró-labore", "Impostos e taxas", "Combustível e transporte", "Outras"]


class DespesaRecorrente(Base):
    """Despesa que se repete todo mês (ex.: link de internet de um cliente) e vira uma conta a pagar por mês."""
    __tablename__ = "despesas_recorrentes"
    id: Mapped[int] = mapped_column(primary_key=True)
    descricao: Mapped[str] = mapped_column(String(200))
    fornecedor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    categoria: Mapped[str | None] = mapped_column(String(60), nullable=True)
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id", ondelete="SET NULL"), nullable=True,
                                                   index=True)
    valor: Mapped[int] = mapped_column(Integer, default=0)                   # centavos por mês
    dia_vencimento: Mapped[int] = mapped_column(Integer, default=10)
    inicio: Mapped[date] = mapped_column(Date)
    fim: Mapped[date | None] = mapped_column(Date, nullable=True)
    forma: Mapped[str | None] = mapped_column(String(15), nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    observacoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente = relationship("Cliente")


class ContaPagar(Base):
    __tablename__ = "contas_pagar"
    __table_args__ = (UniqueConstraint("despesa_id", "competencia"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    descricao: Mapped[str] = mapped_column(String(200))
    fornecedor: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    fornecedor_id: Mapped[int | None] = mapped_column(ForeignKey("fornecedores.id", ondelete="SET NULL"), nullable=True)
    compra_id: Mapped[int | None] = mapped_column(ForeignKey("compras.id", ondelete="SET NULL"), nullable=True, index=True)
    categoria: Mapped[str | None] = mapped_column(String(60), nullable=True)
    cliente_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id", ondelete="SET NULL"), nullable=True,
                                                   index=True)
    despesa_id: Mapped[int | None] = mapped_column(ForeignKey("despesas_recorrentes.id", ondelete="SET NULL"),
                                                   nullable=True)
    competencia: Mapped[str | None] = mapped_column(String(7), nullable=True)   # "2026-11" (recorrentes)
    parcela: Mapped[int] = mapped_column(Integer, default=1)
    total_parcelas: Mapped[int] = mapped_column(Integer, default=1)
    valor: Mapped[int] = mapped_column(Integer)                              # centavos
    vencimento: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(10), default="aberto", index=True)   # aberto / pago / cancelado
    pago_em: Mapped[date | None] = mapped_column(Date, nullable=True)
    valor_pago: Mapped[int | None] = mapped_column(Integer, nullable=True)
    forma: Mapped[str | None] = mapped_column(String(15), nullable=True)
    codigo_pagamento: Mapped[str | None] = mapped_column(Text, nullable=True)  # linha digitável ou PIX copia e cola
    anexo: Mapped[str | None] = mapped_column(String(120), nullable=True)      # boleto / nota
    comprovante: Mapped[str | None] = mapped_column(String(120), nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    inter_idem: Mapped[str | None] = mapped_column(String(40), nullable=True)       # pagamento pelo Inter
    inter_codigo: Mapped[str | None] = mapped_column(String(60), nullable=True)
    inter_tipo: Mapped[str | None] = mapped_column(String(8), nullable=True)        # boleto / pix
    inter_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    inter_erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    inter_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente = relationship("Cliente")
    despesa = relationship("DespesaRecorrente")

    def situacao(self, hoje):
        if self.status != "aberto":
            return self.status
        if self.vencimento < hoje:
            return "vencido"
        return "hoje" if self.vencimento == hoje else "aberto"

    def dias_atraso(self, hoje):
        return max(0, (hoje - self.vencimento).days) if self.status == "aberto" else 0

    @property
    def parcela_fmt(self):
        if self.competencia:
            return f"mensal {self.competencia[5:]}/{self.competencia[:4]}"
        return "parcela única" if self.total_parcelas <= 1 else f"parcela {self.parcela}/{self.total_parcelas}"


class ChaveAcesso(Base):
    """Chave de acesso (passkey / WebAuthn): entrar com reconhecimento facial, digital ou Windows Hello."""
    __tablename__ = "chaves_acesso"
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id", ondelete="CASCADE"), index=True)
    credencial_id: Mapped[str] = mapped_column(String(400), unique=True, index=True)   # base64url
    chave_publica: Mapped[str] = mapped_column(Text)                                   # base64url (COSE)
    contador: Mapped[int] = mapped_column(Integer, default=0)
    nome: Mapped[str] = mapped_column(String(80))
    transportes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    ultimo_uso: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    usuario = relationship("Usuario", backref=backref("chaves", cascade="all, delete-orphan",
                                                      order_by="ChaveAcesso.id"))


class ConversaURA(Base):
    """Em que passo da URA do WhatsApp cada telefone está."""
    __tablename__ = "conversas_ura"
    id: Mapped[int] = mapped_column(primary_key=True)
    telefone: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    etapa: Mapped[str | None] = mapped_column(String(20), nullable=True)
    dados: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ultima_msg_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


def itens_pedido(txt):
    """Itens do pedido/OC/OS: um por linha (ou separados por ; ), no máximo 99 de até 60 caracteres."""
    import re as _re
    return [x.strip()[:60] for x in _re.split(r"[\n;]+", txt or "") if x.strip()][:99]


STATUS_NFSE = {
    "processando": ("Enviando", "#B07000"),
    "autorizada": ("Autorizada", "#1E7B34"),
    "rejeitada": ("Rejeitada", "#B3261E"),
    "cancelada": ("Cancelada", "#8A94A3"),
}


class NotaServico(Base):
    """NFS-e Nacional: a DPS enviada à Sefin e a nota devolvida."""
    __tablename__ = "nfse"
    __table_args__ = (UniqueConstraint("ambiente", "serie", "ndps", name="uq_nfse_dps"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    ambiente: Mapped[str] = mapped_column(String(12), default="homologacao", index=True)   # producao / homologacao
    serie: Mapped[int] = mapped_column(Integer, default=1)
    ndps: Mapped[int] = mapped_column(Integer)
    id_dps: Mapped[str] = mapped_column(String(45), index=True)
    status: Mapped[str] = mapped_column(String(12), default="processando", index=True)
    cliente_fiscal_id: Mapped[int] = mapped_column(ForeignKey("clientes_fiscais.id"), index=True)
    titulo_id: Mapped[int | None] = mapped_column(ForeignKey("titulos.id", ondelete="SET NULL"), nullable=True, index=True)
    catalogo_id: Mapped[int | None] = mapped_column(ForeignKey("catalogo.id", ondelete="SET NULL"), nullable=True)
    competencia: Mapped[date] = mapped_column(Date)
    descricao: Mapped[str] = mapped_column(Text)
    valor: Mapped[int] = mapped_column(Integer)                       # centavos
    ctribnac: Mapped[str] = mapped_column(String(6))
    ctribmun: Mapped[str | None] = mapped_column(String(3), nullable=True)
    nbs: Mapped[str | None] = mapped_column(String(9), nullable=True)
    local_prestacao: Mapped[str] = mapped_column(String(7))           # IBGE
    doc_tecnico: Mapped[str | None] = mapped_column(String(40), nullable=True)
    doc_referencia: Mapped[str | None] = mapped_column(String(255), nullable=True)
    info_complementar: Mapped[str | None] = mapped_column(Text, nullable=True)
    pedido: Mapped[str | None] = mapped_column(String(60), nullable=True)
    itens_pedido: Mapped[str | None] = mapped_column(Text, nullable=True)
    iss_retido: Mapped[bool] = mapped_column(Boolean, default=False)
    aliquota: Mapped[float | None] = mapped_column(nullable=True)
    valor_iss: Mapped[int | None] = mapped_column(Integer, nullable=True)
    valor_liquido: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chave: Mapped[str | None] = mapped_column(String(50), nullable=True, unique=True)
    numero: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    xml_dps: Mapped[str | None] = mapped_column(Text, nullable=True)
    xml_nfse: Mapped[str | None] = mapped_column(Text, nullable=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    autorizada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    enviada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)         # e-mail ao cliente
    envio_pendente_desde: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)  # esperando o DANFSe oficial
    cancelada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    motivo_cancelamento: Mapped[str | None] = mapped_column(String(255), nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente_fiscal = relationship("ClienteFiscal")
    titulo = relationship("Titulo", backref=backref("notas", order_by="NotaServico.id"))
    catalogo = relationship("ItemCatalogo")
    criado_por = relationship("Usuario")

    @property
    def homologacao(self):
        return self.ambiente != "producao"

    @property
    def lista_itens_pedido(self):
        return itens_pedido(self.itens_pedido)

    @property
    def rotulo(self):
        if self.numero:
            return f"NFS-e {self.numero}" + (" (teste)" if self.homologacao else "")
        return f"DPS nº {self.ndps} (série {self.serie})" + (" (teste)" if self.homologacao else "")


class Recibo(Base):
    """Recibo de pagamento (contratos/clientes que não precisam de nota fiscal). Numeração sequencial própria."""
    __tablename__ = "recibos"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    cliente_fiscal_id: Mapped[int] = mapped_column(ForeignKey("clientes_fiscais.id"), index=True)
    titulo_id: Mapped[int | None] = mapped_column(ForeignKey("titulos.id", ondelete="SET NULL"), nullable=True, index=True)
    valor: Mapped[int] = mapped_column(Integer)                       # centavos
    descricao: Mapped[str] = mapped_column(Text)                      # "referente a …"
    data: Mapped[date] = mapped_column(Date)                          # data do recibo
    forma: Mapped[str | None] = mapped_column(String(15), nullable=True)
    cancelado: Mapped[bool] = mapped_column(Boolean, default=False)
    motivo_cancelamento: Mapped[str | None] = mapped_column(String(255), nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente_fiscal = relationship("ClienteFiscal")
    titulo = relationship("Titulo", backref=backref("recibos", order_by="Recibo.id"))

    @property
    def numero_fmt(self):
        return f"{self.numero:04d}"


STATUS_NFE = {
    "processando": ("Enviando", "#B07000"),
    "autorizada": ("Autorizada", "#1E7B34"),
    "rejeitada": ("Rejeitada", "#B3261E"),
    "denegada": ("Denegada", "#6B1D1D"),
    "cancelada": ("Cancelada", "#8A94A3"),
}


class NotaProduto(Base):
    """NF-e modelo 55 (venda de mercadoria) e o DANFE."""
    __tablename__ = "nfe"
    __table_args__ = (UniqueConstraint("ambiente", "serie", "numero", name="uq_nfe_numero"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    ambiente: Mapped[str] = mapped_column(String(12), default="homologacao", index=True)
    serie: Mapped[int] = mapped_column(Integer, default=1)
    numero: Mapped[int] = mapped_column(Integer)
    chave: Mapped[str] = mapped_column(String(44), unique=True)
    status: Mapped[str] = mapped_column(String(12), default="processando", index=True)
    natureza: Mapped[str] = mapped_column(String(60), default="Venda de mercadoria")
    cliente_fiscal_id: Mapped[int] = mapped_column(ForeignKey("clientes_fiscais.id"), index=True)
    orcamento_id: Mapped[int | None] = mapped_column(ForeignKey("orcamentos.id", ondelete="SET NULL"), nullable=True, index=True)
    titulo_id: Mapped[int | None] = mapped_column(ForeignKey("titulos.id", ondelete="SET NULL"), nullable=True, index=True)
    itens: Mapped[list] = mapped_column(JSON, default=list)   # [{codigo, descricao, ncm, cest, cfop, csosn, origem, unidade, qtd, vunit, vprod, vdesc, vtrib}]
    valor_total: Mapped[int] = mapped_column(Integer, default=0)      # centavos
    forma_pagamento: Mapped[str | None] = mapped_column(String(2), nullable=True)   # tPag
    info_complementar: Mapped[str | None] = mapped_column(Text, nullable=True)
    xml: Mapped[str | None] = mapped_column(Text, nullable=True)       # NFe assinada
    xml_proc: Mapped[str | None] = mapped_column(Text, nullable=True)  # nfeProc (NFe + protocolo)
    xml_cancelamento: Mapped[str | None] = mapped_column(Text, nullable=True)
    protocolo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    recibo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    autorizada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancelada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    motivo_cancelamento: Mapped[str | None] = mapped_column(String(255), nullable=True)
    eventos: Mapped[list | None] = mapped_column(JSON, nullable=True)   # cartas de correção [{seq, texto, protocolo, em, xml}]
    enviada_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)   # DANFE/XML enviados ao cliente
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    cliente_fiscal = relationship("ClienteFiscal")
    orcamento = relationship("Orcamento", backref=backref("notas_produto", order_by="NotaProduto.id"))
    titulo = relationship("Titulo")
    criado_por = relationship("Usuario")

    @property
    def homologacao(self):
        return self.ambiente != "producao"

    @property
    def dest_contribuinte(self):
        ie = "".join(c for c in (self.cliente_fiscal.ie or "") if c.isdigit()) if self.cliente_fiscal else ""
        return bool(ie)

    @property
    def rotulo(self):
        return f"NF-e {self.numero}" + (" (teste)" if self.homologacao else "")

    @property
    def chave_fmt(self):
        return " ".join(self.chave[i:i + 4] for i in range(0, 44, 4))


class InutilizacaoNfe(Base):
    """Faixa de números de NF-e inutilizada na SEFAZ (números pulados, que nunca viraram nota)."""
    __tablename__ = "nfe_inutilizacoes"

    id: Mapped[int] = mapped_column(primary_key=True)
    ambiente: Mapped[str] = mapped_column(String(12), index=True)
    serie: Mapped[int] = mapped_column(Integer)
    numero_ini: Mapped[int] = mapped_column(Integer)
    numero_fim: Mapped[int] = mapped_column(Integer)
    justificativa: Mapped[str] = mapped_column(String(255))
    protocolo: Mapped[str | None] = mapped_column(String(20), nullable=True)
    xml: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MensagemWhatsApp(Base):
    """Resposta do cliente pelo WhatsApp, registrada no chamado em que a equipe estava conversando com ele."""
    __tablename__ = "mensagens_whatsapp"

    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id", ondelete="CASCADE"), index=True)
    telefone: Mapped[str] = mapped_column(String(20))
    nome: Mapped[str | None] = mapped_column(String(120), nullable=True)
    texto: Mapped[str] = mapped_column(Text)
    lida: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    chamado = relationship("Chamado", back_populates="mensagens")


class MovimentoEstoque(Base):
    """Entrada, saída (peça usada em chamado), estorno ou ajuste de inventário de um produto do catálogo."""
    __tablename__ = "estoque_movimentos"

    id: Mapped[int] = mapped_column(primary_key=True)
    catalogo_id: Mapped[int] = mapped_column(ForeignKey("catalogo.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(8))                        # entrada / saida / estorno / ajuste
    quantidade: Mapped[float] = mapped_column()                         # sempre positiva (no ajuste: a diferença, com sinal)
    saldo_apos: Mapped[float] = mapped_column(default=0)
    custo_unitario: Mapped[int | None] = mapped_column(Integer, nullable=True)   # centavos, na data do movimento
    chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id", ondelete="SET NULL"), nullable=True, index=True)
    observacao: Mapped[str | None] = mapped_column(String(200), nullable=True)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    item = relationship("ItemCatalogo")
    chamado = relationship("Chamado")
    autor = relationship("Usuario")


TIPOS_PAGAMENTO_RH = {"salario": "Salário", "adiantamento": "Adiantamento (vale)", "transporte": "Vale-transporte",
                      "refeicao": "Refeição", "beneficio": "Benefício", "outro": "Outro pagamento"}
STATUS_PAGAMENTO_RH = {"pago": ("Pago", "#2E7D4F"), "pendente": ("Aguardando o banco", "#B07A00"),
                       "agendado": ("Agendado", "#1F5FA8"),
                       "falhou": ("Não saiu", "#B3261E"), "cancelado": ("Cancelado", "#8A94A3")}


class PagamentoFuncionario(Base):
    """Folha: salário, adiantamento (descontado do próximo salário), transporte, refeição e outros pagamentos."""
    __tablename__ = "rh_pagamentos"

    id: Mapped[int] = mapped_column(primary_key=True)
    funcionario_id: Mapped[int] = mapped_column(ForeignKey("rh_funcionarios.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(12), index=True)
    competencia: Mapped[str | None] = mapped_column(String(7), nullable=True, index=True)   # salário: "2026-12"
    data: Mapped[date] = mapped_column(Date, index=True)
    valor: Mapped[int] = mapped_column(Integer)                                # centavos pagos
    bruto: Mapped[int | None] = mapped_column(Integer, nullable=True)          # salário antes dos descontos
    he_minutos: Mapped[int | None] = mapped_column(Integer, nullable=True)     # horas extras pagas (banco de horas)
    he_valor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    beneficios: Mapped[list | None] = mapped_column(JSON, nullable=True)       # benefícios em dinheiro somados ao salário
    descricao: Mapped[str | None] = mapped_column(String(200), nullable=True)
    desconta: Mapped[bool] = mapped_column(Boolean, default=False)             # entra como desconto no próximo salário
    abatido_em_id: Mapped[int | None] = mapped_column(ForeignKey("rh_pagamentos.id", ondelete="SET NULL"), nullable=True)
    forma: Mapped[str] = mapped_column(String(10), default="manual")           # pix_inter / manual
    status: Mapped[str] = mapped_column(String(10), default="pago", index=True)
    pix_chave: Mapped[str | None] = mapped_column(String(100), nullable=True)
    idempotencia: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pix_codigo: Mapped[str | None] = mapped_column(String(60), nullable=True)
    pix_e2e: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pix_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pix_recebedor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    conta_pagar_id: Mapped[int | None] = mapped_column(ForeignKey("contas_pagar.id", ondelete="SET NULL"), nullable=True)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    funcionario = relationship("Funcionario")
    abatidos = relationship("PagamentoFuncionario", foreign_keys=[abatido_em_id])

    @property
    def descontos(self):
        return (self.bruto or self.valor) - self.valor


TIPOS_DESPESA_CHAMADO = {"estacionamento": "Estacionamento", "pedagio": "Pedágio", "combustivel": "Combustível",
                         "transporte": "Uber / transporte", "alimentacao": "Alimentação", "material": "Material comprado na rua",
                         "outro": "Outra despesa"}


class DespesaChamado(Base):
    """Despesa de um atendimento (estacionamento, pedágio...). Entra no custo do chamado e na rentabilidade do cliente."""
    __tablename__ = "chamado_despesas"

    id: Mapped[int] = mapped_column(primary_key=True)
    chamado_id: Mapped[int] = mapped_column(ForeignKey("chamados.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(15))
    valor: Mapped[int] = mapped_column(Integer)                                # centavos
    data: Mapped[date] = mapped_column(Date, index=True)
    descricao: Mapped[str | None] = mapped_column(String(200), nullable=True)
    pago_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)   # quem pagou do bolso
    reembolsar: Mapped[bool] = mapped_column(Boolean, default=False)           # a empresa deve devolver a quem pagou
    reembolsado_em: Mapped[date | None] = mapped_column(Date, nullable=True)
    comprovante: Mapped[str | None] = mapped_column(String(120), nullable=True)   # foto ou PDF do recibo
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    chamado = relationship("Chamado")
    pago_por = relationship("Usuario", foreign_keys=[pago_por_id])


FORMAS_BENEFICIO = {"entrega": "Entregue (item: cesta básica, kit…)", "folha": "Em dinheiro, junto com o salário",
                    "pix": "Em dinheiro, pago à parte (Pix ou por fora)"}


class BeneficioRH(Base):
    """Benefício dado aos funcionários (ex.: cesta básica), com as regras para ter direito no mês."""
    __tablename__ = "rh_beneficios"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(80))
    descricao: Mapped[str | None] = mapped_column(String(300), nullable=True)
    forma: Mapped[str] = mapped_column(String(10), default="entrega")
    valor: Mapped[int] = mapped_column(Integer, default=0)            # centavos (dinheiro) ou custo estimado (entrega)
    max_atrasos: Mapped[int | None] = mapped_column(Integer, nullable=True)   # perde o direito COM este nº de atrasos
    max_faltas: Mapped[int | None] = mapped_column(Integer, nullable=True)    # perde o direito com este nº de faltas
    funcionarios: Mapped[list | None] = mapped_column(JSON, nullable=True)    # ids; vazio = todos
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def regra_texto(self):
        r = []
        if self.max_atrasos:
            r.append(f"perde com {self.max_atrasos} atraso{'s' if self.max_atrasos > 1 else ''} no mês")
        if self.max_faltas:
            r.append(f"perde com {self.max_faltas} falta{'s' if self.max_faltas > 1 else ''} no mês")
        return "; ".join(r) or "sem regra: todos têm direito"


class BeneficioConcessao(Base):
    """O benefício de um funcionário num mês: decisão manual, entrega ou pagamento."""
    __tablename__ = "rh_beneficio_concessoes"
    __table_args__ = (UniqueConstraint("beneficio_id", "funcionario_id", "competencia"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    beneficio_id: Mapped[int] = mapped_column(ForeignKey("rh_beneficios.id", ondelete="CASCADE"), index=True)
    funcionario_id: Mapped[int] = mapped_column(ForeignKey("rh_funcionarios.id", ondelete="CASCADE"), index=True)
    competencia: Mapped[str] = mapped_column(String(7), index=True)
    decisao: Mapped[str | None] = mapped_column(String(10), nullable=True)   # conceder / negar (manual, vence a regra)
    motivo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="pendente")       # pendente / entregue / pago / na_folha
    entregue_em: Mapped[date | None] = mapped_column(Date, nullable=True)
    pagamento_id: Mapped[int | None] = mapped_column(ForeignKey("rh_pagamentos.id", ondelete="SET NULL"), nullable=True)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    beneficio = relationship("BeneficioRH")
    funcionario = relationship("Funcionario")


# ------------------------------------------------------------------ compras
class Fornecedor(Base):
    """Cadastro de fornecedores (distribuidores, lojas, prestadores)."""
    __tablename__ = "fornecedores"

    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(160), index=True)              # razão social
    nome_fantasia: Mapped[str | None] = mapped_column(String(160), nullable=True)
    documento: Mapped[str | None] = mapped_column(String(14), nullable=True, index=True)   # CNPJ/CPF, só dígitos
    ie: Mapped[str | None] = mapped_column(String(20), nullable=True)
    contato: Mapped[str | None] = mapped_column(String(120), nullable=True)
    email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    telefone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    cep: Mapped[str | None] = mapped_column(String(8), nullable=True)
    logradouro: Mapped[str | None] = mapped_column(String(160), nullable=True)
    numero: Mapped[str | None] = mapped_column(String(20), nullable=True)
    complemento: Mapped[str | None] = mapped_column(String(80), nullable=True)
    bairro: Mapped[str | None] = mapped_column(String(80), nullable=True)
    municipio: Mapped[str | None] = mapped_column(String(80), nullable=True)
    uf: Mapped[str | None] = mapped_column(String(2), nullable=True)
    categorias: Mapped[str | None] = mapped_column(String(200), nullable=True)   # o que vende (texto livre)
    pix_chave: Mapped[str | None] = mapped_column(String(100), nullable=True)
    observacoes: Mapped[str | None] = mapped_column(Text, nullable=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def exibicao(self):
        return self.nome_fantasia or self.nome

    @property
    def endereco(self):
        partes = [f"{self.logradouro or ''}{', ' + self.numero if self.numero else ''}".strip(", "), self.bairro,
                  f"{self.municipio or ''}{'/' + self.uf if self.uf else ''}".strip("/")]
        return " · ".join(p for p in partes if p)


STATUS_SOLICITACAO = {"solicitada": ("Aguardando aprovação", "#B07A00"), "aprovada": ("Aprovada", "#1F5FA8"),
                      "cotacao": ("Em cotação", "#6B4EA2"), "comprada": ("Comprada", "#2E7D4F"),
                      "recebida": ("Recebida", "#2E7D4F"), "recusada": ("Recusada", "#B3261E"),
                      "cancelada": ("Cancelada", "#8A94A3")}
DESTINOS_COMPRA = {"estoque": "Estoque", "chamado": "Direto para um chamado", "interno": "Uso interno / ferramenta"}


class SolicitacaoCompra(Base):
    """Pedido de material ou ferramenta feito pelo técnico (ou pelo escritório)."""
    __tablename__ = "compras_solicitacoes"

    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    solicitante_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id", ondelete="SET NULL"), nullable=True, index=True)
    destino: Mapped[str] = mapped_column(String(10), default="estoque")
    motivo: Mapped[str] = mapped_column(Text)
    urgente: Mapped[bool] = mapped_column(Boolean, default=False)
    precisa_ate: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="solicitada", index=True)
    aprovado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    aprovado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resposta: Mapped[str | None] = mapped_column(String(300), nullable=True)       # motivo da recusa / observação
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    solicitante = relationship("Usuario", foreign_keys=[solicitante_id])
    aprovado_por = relationship("Usuario", foreign_keys=[aprovado_por_id])
    chamado = relationship("Chamado")
    itens = relationship("ItemSolicitacao", back_populates="solicitacao", cascade="all, delete-orphan",
                         order_by="ItemSolicitacao.ordem")

    @property
    def numero_fmt(self):
        return f"SC-{self.numero:04d}"

    @property
    def total_estimado(self):
        return sum(round((i.quantidade or 0) * (i.valor_estimado or 0)) for i in self.itens)


class ItemSolicitacao(Base):
    __tablename__ = "compras_solicitacao_itens"

    id: Mapped[int] = mapped_column(primary_key=True)
    solicitacao_id: Mapped[int] = mapped_column(ForeignKey("compras_solicitacoes.id", ondelete="CASCADE"), index=True)
    ordem: Mapped[int] = mapped_column(Integer, default=0)
    catalogo_id: Mapped[int | None] = mapped_column(ForeignKey("catalogo.id", ondelete="SET NULL"), nullable=True)
    descricao: Mapped[str] = mapped_column(String(250))
    tipo: Mapped[str] = mapped_column(String(10), default="material")           # material / ferramenta
    quantidade: Mapped[float] = mapped_column(default=1)
    unidade: Mapped[str] = mapped_column(String(6), default="UN")
    valor_estimado: Mapped[int | None] = mapped_column(Integer, nullable=True)   # centavos por unidade

    solicitacao = relationship("SolicitacaoCompra", back_populates="itens")
    item = relationship("ItemCatalogo")


class Cotacao(Base):
    """Cotação enviada por e-mail a vários fornecedores; cada um responde pelo link."""
    __tablename__ = "compras_cotacoes"

    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    titulo: Mapped[str] = mapped_column(String(160))
    solicitacao_id: Mapped[int | None] = mapped_column(ForeignKey("compras_solicitacoes.id", ondelete="SET NULL"), nullable=True)
    prazo: Mapped[date | None] = mapped_column(Date, nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="aberta")       # aberta / encerrada / cancelada
    escolhido_id: Mapped[int | None] = mapped_column(Integer, nullable=True)      # CotacaoFornecedor escolhido
    justificativa: Mapped[str | None] = mapped_column(String(300), nullable=True)
    compra_id: Mapped[int | None] = mapped_column(Integer, nullable=True)         # compra gerada
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    solicitacao = relationship("SolicitacaoCompra")
    itens = relationship("ItemCotacao", back_populates="cotacao", cascade="all, delete-orphan", order_by="ItemCotacao.ordem")
    fornecedores = relationship("CotacaoFornecedor", back_populates="cotacao", cascade="all, delete-orphan",
                                foreign_keys="CotacaoFornecedor.cotacao_id", order_by="CotacaoFornecedor.id")

    @property
    def numero_fmt(self):
        return f"COT-{self.numero:04d}"


class ItemCotacao(Base):
    __tablename__ = "compras_cotacao_itens"

    id: Mapped[int] = mapped_column(primary_key=True)
    cotacao_id: Mapped[int] = mapped_column(ForeignKey("compras_cotacoes.id", ondelete="CASCADE"), index=True)
    ordem: Mapped[int] = mapped_column(Integer, default=0)
    catalogo_id: Mapped[int | None] = mapped_column(ForeignKey("catalogo.id", ondelete="SET NULL"), nullable=True)
    descricao: Mapped[str] = mapped_column(String(250))
    quantidade: Mapped[float] = mapped_column(default=1)
    unidade: Mapped[str] = mapped_column(String(6), default="UN")

    cotacao = relationship("Cotacao", back_populates="itens")


class CotacaoFornecedor(Base):
    """Convite de um fornecedor para a cotação e a resposta dele (preço por item, prazo, frete, condições)."""
    __tablename__ = "compras_cotacao_fornecedores"

    id: Mapped[int] = mapped_column(primary_key=True)
    cotacao_id: Mapped[int] = mapped_column(ForeignKey("compras_cotacoes.id", ondelete="CASCADE"), index=True)
    fornecedor_id: Mapped[int] = mapped_column(ForeignKey("fornecedores.id", ondelete="CASCADE"))
    token: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    enviado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    erro_envio: Mapped[str | None] = mapped_column(String(300), nullable=True)
    respondido_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    precos: Mapped[dict | None] = mapped_column(JSON, nullable=True)            # {item_id: centavos por unidade}
    frete: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prazo_entrega_dias: Mapped[int | None] = mapped_column(Integer, nullable=True)
    condicoes: Mapped[str | None] = mapped_column(String(200), nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    respondente: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lancado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)  # resposta por telefone

    cotacao = relationship("Cotacao", back_populates="fornecedores", foreign_keys=[cotacao_id])
    fornecedor = relationship("Fornecedor")

    def preco(self, item_id):
        v = (self.precos or {}).get(str(item_id))
        return int(v) if v not in (None, "") else None

    def total(self, itens):
        if not self.respondido_em:
            return None
        soma = sum(round(it.quantidade * (self.preco(it.id) or 0)) for it in itens if self.preco(it.id) is not None)
        return soma + (self.frete or 0)

    def completo(self, itens):
        return bool(self.respondido_em) and all(self.preco(it.id) is not None for it in itens)


STATUS_COMPRA = {"comprada": ("Comprada — aguardando entrega", "#1F5FA8"), "parcial": ("Recebida em parte", "#B07A00"),
                 "recebida": ("Recebida", "#2E7D4F"), "cancelada": ("Cancelada", "#8A94A3")}


class Compra(Base):
    """Compra feita a um fornecedor, com nota fiscal, pagamento, recebimento e destino do material."""
    __tablename__ = "compras"

    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    fornecedor_id: Mapped[int | None] = mapped_column(ForeignKey("fornecedores.id", ondelete="SET NULL"), nullable=True)
    solicitacao_id: Mapped[int | None] = mapped_column(ForeignKey("compras_solicitacoes.id", ondelete="SET NULL"), nullable=True)
    cotacao_id: Mapped[int | None] = mapped_column(ForeignKey("compras_cotacoes.id", ondelete="SET NULL"), nullable=True)
    data: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(10), default="comprada", index=True)
    destino: Mapped[str] = mapped_column(String(10), default="estoque")
    chamado_id: Mapped[int | None] = mapped_column(ForeignKey("chamados.id", ondelete="SET NULL"), nullable=True, index=True)
    frete: Mapped[int] = mapped_column(Integer, default=0)
    desconto: Mapped[int] = mapped_column(Integer, default=0)
    nf_numero: Mapped[str | None] = mapped_column(String(20), nullable=True)
    nf_chave: Mapped[str | None] = mapped_column(String(44), nullable=True, index=True)
    nf_data: Mapped[date | None] = mapped_column(Date, nullable=True)
    nf_arquivo: Mapped[str | None] = mapped_column(String(120), nullable=True)
    nf_xml: Mapped[str | None] = mapped_column(Text, nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    recebido_em: Mapped[date | None] = mapped_column(Date, nullable=True)
    recebido_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    fornecedor = relationship("Fornecedor")
    solicitacao = relationship("SolicitacaoCompra")
    cotacao = relationship("Cotacao", foreign_keys=[cotacao_id])
    chamado = relationship("Chamado")
    recebido_por = relationship("Usuario", foreign_keys=[recebido_por_id])
    itens = relationship("ItemCompra", back_populates="compra", cascade="all, delete-orphan", order_by="ItemCompra.ordem")

    @property
    def numero_fmt(self):
        return f"PC-{self.numero:04d}"

    @property
    def subtotal(self):
        return sum(i.total for i in self.itens)

    @property
    def total(self):
        return self.subtotal + (self.frete or 0) - (self.desconto or 0)

    @property
    def pendentes(self):
        return [i for i in self.itens if (i.quantidade_recebida or 0) < i.quantidade]


class ItemCompra(Base):
    __tablename__ = "compras_itens"

    id: Mapped[int] = mapped_column(primary_key=True)
    compra_id: Mapped[int] = mapped_column(ForeignKey("compras.id", ondelete="CASCADE"), index=True)
    ordem: Mapped[int] = mapped_column(Integer, default=0)
    catalogo_id: Mapped[int | None] = mapped_column(ForeignKey("catalogo.id", ondelete="SET NULL"), nullable=True)
    codigo_fornecedor: Mapped[str | None] = mapped_column(String(60), nullable=True)
    descricao: Mapped[str] = mapped_column(String(250))
    ncm: Mapped[str | None] = mapped_column(String(8), nullable=True)
    unidade: Mapped[str] = mapped_column(String(6), default="UN")
    quantidade: Mapped[float] = mapped_column(default=1)
    valor_unitario: Mapped[int] = mapped_column(Integer, default=0)       # centavos
    quantidade_recebida: Mapped[float] = mapped_column(default=0)

    compra = relationship("Compra", back_populates="itens")
    item = relationship("ItemCatalogo")

    @property
    def total(self):
        return round(self.quantidade * self.valor_unitario)


# ------------------------------------------------------------------ NF-e de compra baixadas da SEFAZ (Distribuição DF-e)
STATUS_NOTA_RECEBIDA = {"resumo": ("Só o resumo", "#B07A00"), "completa": ("A lançar", "#1F5FA8"),
                        "lancada": ("Lançada", "#2E7D4F"), "ignorada": ("Ignorada", "#8A94A3"),
                        "desconhecida": ("Desconhecida", "#B3261E"), "nao_realizada": ("Operação não realizada", "#B3261E")}
MANIFESTACOES = {"ciencia": "Ciência da operação", "confirmada": "Operação confirmada",
                 "desconhecida": "Desconhecimento da operação", "nao_realizada": "Operação não realizada"}


class NotaRecebida(Base):
    """NF-e emitida contra o CNPJ da empresa, achada na SEFAZ (Ambiente Nacional)."""
    __tablename__ = "notas_recebidas"
    id: Mapped[int] = mapped_column(primary_key=True)
    chave: Mapped[str] = mapped_column(String(44), unique=True, index=True)
    nsu: Mapped[str | None] = mapped_column(String(15), nullable=True)
    numero: Mapped[str | None] = mapped_column(String(12), nullable=True)
    emitente_doc: Mapped[str | None] = mapped_column(String(14), nullable=True, index=True)
    emitente_nome: Mapped[str | None] = mapped_column(String(160), nullable=True)
    emitente_ie: Mapped[str | None] = mapped_column(String(20), nullable=True)
    emissao: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    valor: Mapped[int] = mapped_column(Integer, default=0)
    tipo_nf: Mapped[str | None] = mapped_column(String(1), nullable=True)          # 0 entrada (devolução etc.) / 1 saída
    situacao: Mapped[str] = mapped_column(String(12), default="autorizada")       # autorizada / denegada / cancelada
    status: Mapped[str] = mapped_column(String(14), default="resumo", index=True)
    manifestacao: Mapped[str | None] = mapped_column(String(14), nullable=True)
    manifestado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    justificativa: Mapped[str | None] = mapped_column(String(255), nullable=True)
    xml: Mapped[str | None] = mapped_column(Text, nullable=True)
    erro: Mapped[str | None] = mapped_column(String(300), nullable=True)
    tentativas_xml: Mapped[int] = mapped_column(Integer, default=0)
    compra_id: Mapped[int | None] = mapped_column(ForeignKey("compras.id", ondelete="SET NULL"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    compra = relationship("Compra")


class DistDFeControle(Base):
    """Onde parou a consulta à SEFAZ (último NSU) e quando pode consultar de novo (regra de consumo indevido)."""
    __tablename__ = "nfe_dist_controle"
    id: Mapped[int] = mapped_column(primary_key=True)
    ambiente: Mapped[str] = mapped_column(String(12), unique=True)
    cnpj: Mapped[str | None] = mapped_column(String(14), nullable=True)
    ult_nsu: Mapped[str] = mapped_column(String(15), default="000000000000000")
    max_nsu: Mapped[str | None] = mapped_column(String(15), nullable=True)
    proxima: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ultima: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resultado: Mapped[str | None] = mapped_column(String(300), nullable=True)


# ------------------------------------------------------------------ topologia de rede
TIPOS_CONEXAO = {"cabo": "Cabo de rede", "poe": "Cabo PoE", "fibra": "Fibra", "wifi": "Wi-Fi", "radio": "Rádio / enlace",
                 "outro": "Outro"}


class RedeUnidade(Base):
    """Faixa de rede (sub-rede/VLAN) de uma unidade, para controle de IPs."""
    __tablename__ = "redes_unidade"
    id: Mapped[int] = mapped_column(primary_key=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidades.id", ondelete="CASCADE"), index=True)
    nome: Mapped[str] = mapped_column(String(80))
    cidr: Mapped[str] = mapped_column(String(43))               # 192.168.1.0/24
    vlan: Mapped[str | None] = mapped_column(String(10), nullable=True)
    gateway: Mapped[str | None] = mapped_column(String(45), nullable=True)
    dhcp_inicio: Mapped[str | None] = mapped_column(String(45), nullable=True)
    dhcp_fim: Mapped[str | None] = mapped_column(String(45), nullable=True)
    dns: Mapped[str | None] = mapped_column(String(120), nullable=True)
    observacao: Mapped[str | None] = mapped_column(String(300), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
