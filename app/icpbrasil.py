"""Confiança nos certificados ICP-Brasil para falar com a SEFAZ.

Os servidores da SEFAZ usam certificado da ICP-Brasil, que não vem nas listas de autoridades do Linux/Python
(daí "CERTIFICATE_VERIFY_FAILED"). O contexto TLS da NF-e confia, além das autoridades normais, em:
0. as ACs da ICP-Brasil que vêm com o Nexus (app/icpbrasil_acs.pem): as raízes v5, v10 e v11, conferidas pela
   impressão digital SHA-256 publicada pelo ITI nos relatórios de auditoria WebTrust, e as ACs intermediárias
   cuja assinatura foi conferida contra essas raízes;
1. a cadeia que veio dentro do certificado A1 da empresa (também ICP-Brasil);
2. os certificados das ACs da ICP-Brasil baixados do site oficial do ITI (guardados em dados/icp-brasil);
3. arquivos .crt/.cer/.pem colocados à mão em certificados/icp-brasil ou dados/icp-brasil.
"""
import io
import logging
import os
import ssl
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from . import certificado, config

log = logging.getLogger("chamados.icpbrasil")
URL_ITI = "https://acraiz.icpbrasil.gov.br/credenciadas/CertificadosAC-ICP-Brasil/ACcompactado.zip"
PASTA = config.DADOS_DIR / "icp-brasil"
PASTA_MANUAL = config.BASE_DIR / "certificados" / "icp-brasil"
_cache = {"marca": None, "ctx": None, "baixou_em": 0}
EMBUTIDAS = config.BASE_DIR / "app" / "icpbrasil_acs.pem"
# SHA-256 das raízes, publicadas pelo ITI (relatório WebTrust 2023 da AC-Raiz)
RAIZES_OFICIAIS = {
    "caa53fc6091c6951887c976e378f6ef89aa6377c55d97b6475422b71ed7e9b17",   # AC Raiz Brasileira v5
    "6e0bff069a26994c15de2c4888cc54af84882e5495b7fbf66be9ccffec7489f6",   # AC Raiz Brasileira v10 (SSL)
    "1406710058180fa4081aab3f246f1702429c552a11fa3143b84c88cb3ab8e5e7",   # AC Raiz Brasileira v11
}


def embutidas() -> bytes:
    """ACs que vêm com o Nexus — só se as raízes baterem com as impressões digitais oficiais."""
    from cryptography.hazmat.primitives import hashes
    if not EMBUTIDAS.exists():
        return b""
    dados = EMBUTIDAS.read_bytes()
    certs = x509.load_pem_x509_certificates(dados)
    raizes = {c.fingerprint(hashes.SHA256()).hex() for c in certs if c.issuer == c.subject}
    if raizes != RAIZES_OFICIAIS:
        log.error("icpbrasil_acs.pem com raízes diferentes das oficiais: ignorado")
        return b""
    return dados


def _para_pem(dados: bytes) -> list[bytes]:
    """Aceita PEM (um ou vários) ou DER; devolve lista de PEMs de certificados de AC."""
    out = []
    if b"-----BEGIN CERTIFICATE-----" in dados:
        for c in x509.load_pem_x509_certificates(dados):
            out.append(c.public_bytes(serialization.Encoding.PEM))
        return out
    try:
        out.append(x509.load_der_x509_certificate(dados).public_bytes(serialization.Encoding.PEM))
    except ValueError:
        pass
    return out


def _arquivos():
    for pasta in (PASTA, PASTA_MANUAL):
        if pasta.is_dir():
            for f in sorted(pasta.iterdir()):
                if f.suffix.lower() in (".crt", ".cer", ".pem", ".der"):
                    yield f


def cadeia_local() -> bytes:
    pems = [embutidas()]
    b = certificado.bruto()
    if b:
        try:
            _, crt, cadeia = certificado.abrir(b[0], b[1])
            pems += [c.public_bytes(serialization.Encoding.PEM) for c in (cadeia or [])]
        except Exception:  # noqa: BLE001
            pass
    for f in _arquivos():
        try:
            pems += _para_pem(f.read_bytes())
        except Exception:  # noqa: BLE001
            log.warning("Certificado de AC ignorado: %s", f)
    return b"".join(pems)


def baixar_iti(timeout=40) -> int:
    """Baixa o pacote oficial de ACs da ICP-Brasil (ITI) e guarda os certificados. Devolve quantos guardou."""
    _cache["baixou_em"] = time.time()
    req = urllib.request.Request(URL_ITI, headers={"User-Agent": "NexusDesk"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        dados = r.read()
    PASTA.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(io.BytesIO(dados)) as z:
        for nome in z.namelist():
            if not nome.lower().endswith((".crt", ".cer", ".pem", ".der")) or nome.endswith("/"):
                continue
            for pem in _para_pem(z.read(nome)):
                n += 1
                (PASTA / f"ac_{n:04d}.pem").write_bytes(pem)
    _cache["marca"] = None
    log.info("ICP-Brasil: %s certificados de AC baixados do ITI", n)
    return n


def tem_cadeia_baixada() -> bool:
    return PASTA.is_dir() and any(PASTA.iterdir())


def contexto() -> ssl.SSLContext:
    """Contexto TLS da SEFAZ: certificado A1 do cliente + autoridades normais + ICP-Brasil."""
    b = certificado.bruto()
    if not b:
        raise ValueError("Envie o certificado A1 em Administração → Configurações.")
    extra = cadeia_local()
    marca = hash((b[0], b[1], extra, config.NFE_SSL_VERIFICAR))
    if _cache["marca"] == marca and _cache["ctx"]:
        return _cache["ctx"]
    chave, crt, cadeia = certificado.abrir(b[0], b[1])
    pem = chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()) + crt.public_bytes(serialization.Encoding.PEM)
    for c in cadeia or []:
        pem += c.public_bytes(serialization.Encoding.PEM)
    ctx = ssl.create_default_context()
    if extra:
        try:
            ctx.load_verify_locations(cadata=extra.decode())
        except ssl.SSLError as e:
            log.warning("Cadeia ICP-Brasil com problema: %s", e)
    if not config.NFE_SSL_VERIFICAR:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    fd, tmp = tempfile.mkstemp(suffix=".pem")
    try:
        os.write(fd, pem)
        os.close(fd)
        ctx.load_cert_chain(tmp)
    finally:
        Path(tmp).unlink(missing_ok=True)
    _cache.update(marca=marca, ctx=ctx)
    return ctx


def pode_tentar_baixar() -> bool:
    return time.time() - _cache["baixou_em"] > 6 * 3600


# ------------------------------------------------------------------ cadeia incompleta (servidor sem a AC intermediária)
_aia = {}          # host -> momento da última tentativa


def _certs_de(dados: bytes) -> list:
    """DER, PEM ou PKCS#7 (.p7c/.p7b) -> lista de x509.Certificate."""
    from cryptography.hazmat.primitives.serialization import pkcs7
    if b"-----BEGIN CERTIFICATE-----" in dados:
        return x509.load_pem_x509_certificates(dados)
    if b"-----BEGIN PKCS7-----" in dados:
        return pkcs7.load_pem_pkcs7_certificates(dados)
    try:
        return [x509.load_der_x509_certificate(dados)]
    except ValueError:
        pass
    try:
        return pkcs7.load_der_pkcs7_certificates(dados)
    except ValueError:
        return []


def _url_emissor(cert) -> list[str]:
    try:
        aia = cert.extensions.get_extension_for_oid(x509.oid.ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
    except x509.ExtensionNotFound:
        return []
    return [d.access_location.value for d in aia
            if d.access_method == x509.oid.AuthorityInformationAccessOID.CA_ISSUERS
            and str(d.access_location.value).lower().startswith(("http://", "https://"))]


def _confiaveis() -> list:
    """ACs em que já confiamos: as do sistema + ICP-Brasil (embutidas, do A1, baixadas)."""
    out = []
    for der in ssl.create_default_context().get_ca_certs(binary_form=True):
        try:
            out.append(x509.load_der_x509_certificate(der))
        except ValueError:
            pass
    extra = cadeia_local()
    if extra:
        try:
            out += x509.load_pem_x509_certificates(extra)
        except ValueError:
            pass
    return out


def _emitido_por(filho, pai) -> bool:
    try:
        filho.verify_directly_issued_by(pai)
        return True
    except Exception:  # noqa: BLE001
        return False


def _baixar(url, timeout=20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "NexusDesk"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(200_000)


def _cert_do_servidor(host: str, porta: int = 443, timeout=20):
    """Certificado do servidor, lido sem verificar (só para seguir o AIA; a confiança é conferida depois)."""
    import socket
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    try:
        b = certificado.bruto()
        if b:                                   # a SEFAZ exige o certificado do cliente já no aperto de mão
            chave, crt, _ = certificado.abrir(b[0], b[1])
            pem = chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()) + crt.public_bytes(serialization.Encoding.PEM)
            fd, tmp = tempfile.mkstemp(suffix=".pem")
            try:
                os.write(fd, pem)
                os.close(fd)
                ctx.load_cert_chain(tmp)
            finally:
                Path(tmp).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
    with socket.create_connection((host, porta), timeout=timeout) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        folha = x509.load_der_x509_certificate(t.getpeercert(binary_form=True))
    return folha


def completar_cadeia(host: str, porta: int = 443, timeout=20) -> int:
    """Quando o servidor não manda a AC intermediária ("unable to get local issuer certificate"), segue o endereço
    do emissor gravado no próprio certificado (AIA), baixa as intermediárias e só guarda se a cadeia fechar, com
    assinaturas conferidas, numa AC em que já confiamos. Devolve quantas guardou (0 = nada a fazer)."""
    import socket
    agora = time.time()
    if agora - _aia.get(host, 0) < 3600:
        return 0
    _aia[host] = agora
    folha = _cert_do_servidor(host, porta, timeout)
    confiaveis = _confiaveis()
    cadeia, atual = [], folha
    for _ in range(5):
        if any(_emitido_por(atual, c) for c in confiaveis):
            break
        achou = None
        for url in _url_emissor(atual):
            try:
                for c in _certs_de(_baixar(url)):
                    if _emitido_por(atual, c):
                        achou = c
                        break
            except Exception as e:  # noqa: BLE001
                log.warning("AIA %s: %s", url, e)
            if achou:
                break
        if not achou:
            log.warning("Cadeia de %s não fechou numa AC confiável", host)
            return 0
        cadeia.append(achou)
        atual = achou
    else:
        return 0
    if not cadeia:
        return 0
    PASTA.mkdir(parents=True, exist_ok=True)
    from cryptography.hazmat.primitives import hashes
    for c in cadeia:
        (PASTA / f"aia_{c.fingerprint(hashes.SHA256()).hex()[:16]}.pem").write_bytes(c.public_bytes(serialization.Encoding.PEM))
    _cache["marca"] = None
    log.info("%s: %s AC(s) intermediária(s) baixada(s) pelo AIA", host, len(cadeia))
    return len(cadeia)


def corrigir_verificacao(url: str) -> bool:
    """Tenta resolver um CERTIFICATE_VERIFY_FAILED: primeiro completa a cadeia pelo AIA, depois baixa as ACs do ITI."""
    from urllib.parse import urlparse
    host = urlparse(url).hostname or ""
    try:
        if completar_cadeia(host):
            return True
    except Exception as e:  # noqa: BLE001
        log.warning("Não completei a cadeia de %s: %s", host, e)
    if pode_tentar_baixar():
        try:
            return baixar_iti() > 0
        except Exception as e:  # noqa: BLE001
            log.warning("Não baixei as ACs do ITI: %s", e)
    return False
