"""Cliente mínimo da Gemini API (AI Studio, plano gratuito) via REST.

Só `requests`, sem SDK: o servidor tem pouca memória e o SDK oficial puxa
bastante dependência para três chamadas. O vídeo vai pela File API em upload
resumable lido direto do disco (nunca carregado inteiro na memória).

Funções expostas:
- `analisar_corte`: envia o corte, pede título, legenda, gancho, texto de
  tela e segundo do frame numa chamada só, com saída JSON estruturada.
- `narrar`: gera a narração do gancho com o Gemini TTS e grava um .wav.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import wave
from pathlib import Path

import requests
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_BASE = "https://generativelanguage.googleapis.com"
_TIMEOUT_REQ = 120
_TIMEOUT_ANALISE = 300  # assistir ao corte passa de 1 min mesmo em dia bom
_TIMEOUT_UPLOAD = 600
_ESPERA_PROCESSAMENTO_MAX = 300
_ESPERAS = (60, 120, 240, 300)  # entre as 5 tentativas
_PRIMEIRA_NA_RESERVA = 4  # tentativas 4 e 5 usam o modelo reserva
# Teto de análise + narração somadas, para a postagem não atrasar sem fim.
_TEMPO_TOTAL_MAX = 40 * 60

# Taxa padrão do PCM cru dos modelos TTS 2.5 (16 bits, mono).
_TTS_TAXA = 24000


class ErroGemini(Exception):
    def __init__(self, mensagem: str, status_http: int | None = None) -> None:
        super().__init__(mensagem)
        self.status_http = status_http


class ConteudoCorte(BaseModel):
    titulo: str = Field(min_length=1)
    legenda: str = Field(min_length=1)
    gancho: str = Field(min_length=1)
    texto_tela: str = Field(min_length=1)
    segundo_frame: float = Field(ge=0)


_SCHEMA_RESPOSTA = {
    "type": "OBJECT",
    "properties": {
        "titulo": {"type": "STRING"},
        "legenda": {"type": "STRING"},
        "gancho": {"type": "STRING"},
        "texto_tela": {"type": "STRING"},
        "segundo_frame": {"type": "NUMBER"},
    },
    "required": ["titulo", "legenda", "gancho", "texto_tela", "segundo_frame"],
    "propertyOrdering": ["titulo", "legenda", "gancho", "texto_tela", "segundo_frame"],
}


def _prompt_analise(
    nome_arquivo: str, duracao: float, ganchos_recentes: list[str]
) -> str:
    recentes = ""
    if ganchos_recentes:
        lista = "\n".join(f"- {g}" for g in ganchos_recentes)
        recentes = (
            "\nGanchos já usados em vídeos anteriores (não repita nem faça "
            f"variações próximas deles):\n{lista}\n"
        )
    return f"""Você é o editor do canal Muscultura no YouTube Shorts. O canal \
posta cortes de conversas e da rotina de quem leva a academia e a vida a sério.

Assista ao corte anexado (duração: {duracao:.1f} s; nome provisório do \
arquivo: "{nome_arquivo}") e responda em português do Brasil, só com o JSON \
pedido:

- titulo: título específico do que acontece neste corte, até 70 caracteres, \
que desperte curiosidade sem ser enganoso. Sem hashtags e sem emojis.
- legenda: 2 a 3 frases curtas contextualizando este corte, seguidas de 3 a 5 \
hashtags relevantes, incluindo #shorts.
- gancho: UMA frase curta (no máximo 12 palavras, cerca de 4 segundos \
falada) para ser narrada antes do corte começar. Precisa ser específica deste \
corte, criar curiosidade sem entregar o desfecho e não repetir o título. \
Evite clichês como "você não vai acreditar" ou "fique até o final".
- texto_tela: texto curtíssimo (2 a 6 palavras) que aparece na tela durante a \
narração e complementa o gancho com outra informação, sem repeti-lo.
- segundo_frame: o segundo do corte (pode ter decimais, entre 0 e \
{duracao:.1f}) cujo frame melhor combina com o gancho. Prefira rosto \
expressivo ou ação nítida; evite frames borrados, transições ou de olhos \
fechados.
{recentes}"""


def _erro_http(contexto: str, resp: requests.Response) -> str:
    """'HTTP 429 RESOURCE_EXHAUSTED: You exceeded your current quota...'"""
    try:
        erro = resp.json()["error"]
        detalhe = f"{erro.get('status', '')}: {erro.get('message', '')}".strip()
    except (ValueError, KeyError, TypeError):
        detalhe = resp.text
    return f"{contexto}HTTP {resp.status_code} {detalhe[:400]}"


class GeminiClient:
    def __init__(self, api_key: str) -> None:
        self._sessao = requests.Session()
        self._sessao.headers["x-goog-api-key"] = api_key
        self._limite = time.monotonic() + _TEMPO_TOTAL_MAX
        self.modelo_usado: str | None = None  # quem respondeu a análise

    # ---------------------------------------------------------------- HTTP

    def _post_json(
        self,
        url: str,
        corpo: dict,
        timeout: float = _TIMEOUT_REQ,
        url_reserva: str | None = None,
    ) -> tuple[dict, bool]:
        """POST com novas tentativas para rede/429/5xx: em picos de demanda o
        plano grátis devolve 503 ou simplesmente não responde.

        Com `url_reserva`, as últimas tentativas vão para ela (outro modelo).
        Devolve a resposta e se ela veio da reserva."""
        ultimo_erro = ""
        status_http: int | None = None
        total = len(_ESPERAS) + 1
        for tentativa in range(1, total + 1):
            na_reserva = url_reserva is not None and tentativa >= _PRIMEIRA_NA_RESERVA
            status_http = None
            restante = self._limite - time.monotonic()
            try:
                resp = self._sessao.post(
                    url_reserva if na_reserva else url,
                    json=corpo,
                    timeout=max(10, min(timeout, restante)),
                )
            except requests.RequestException as exc:
                ultimo_erro = f"erro de rede: {exc}"
            else:
                if resp.ok:
                    return resp.json(), na_reserva
                ultimo_erro = _erro_http("", resp)
                status_http = resp.status_code
                if status_http != 429 and status_http < 500:
                    if not na_reserva:
                        break
                    # Reserva inválida (nome errado, desativada): volta ao
                    # modelo principal no que ainda restar de tentativas.
                    url_reserva = None
            if tentativa == total:
                break
            espera = _ESPERAS[tentativa - 1]
            if time.monotonic() + espera >= self._limite:
                logger.warning("Gemini: tempo total esgotado, desistindo")
                break
            logger.warning(
                "Gemini falhou na tentativa %d de %d (%s), tentando de novo em %ds",
                tentativa, total, ultimo_erro[:200], espera,
            )  # fmt: skip
            time.sleep(espera)
        raise ErroGemini(ultimo_erro, status_http)

    # ----------------------------------------------------------- File API

    def enviar_arquivo(self, caminho: Path, mime: str = "video/mp4") -> dict:
        tamanho = caminho.stat().st_size
        inicio = self._sessao.post(
            f"{_BASE}/upload/v1beta/files",
            headers={
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(tamanho),
                "X-Goog-Upload-Header-Content-Type": mime,
            },
            json={"file": {"display_name": "corte"}},
            timeout=_TIMEOUT_REQ,
        )
        if not inicio.ok:
            raise ErroGemini(_erro_http("File API (início) ", inicio))
        url_upload = inicio.headers.get("x-goog-upload-url")
        if not url_upload:
            raise ErroGemini("File API não devolveu x-goog-upload-url")

        with caminho.open("rb") as f:  # streaming do disco
            envio = self._sessao.post(
                url_upload,
                headers={
                    "Content-Length": str(tamanho),
                    "X-Goog-Upload-Offset": "0",
                    "X-Goog-Upload-Command": "upload, finalize",
                },
                data=f,
                timeout=_TIMEOUT_UPLOAD,
            )
        if not envio.ok:
            raise ErroGemini(_erro_http("File API (envio) ", envio))
        return envio.json()["file"]

    def aguardar_ativo(self, arquivo: dict) -> dict:
        nome = arquivo["name"]
        limite = time.monotonic() + _ESPERA_PROCESSAMENTO_MAX
        while arquivo.get("state") == "PROCESSING":
            if time.monotonic() > limite:
                raise ErroGemini("Vídeo ficou tempo demais em PROCESSING")
            time.sleep(5)
            resp = self._sessao.get(f"{_BASE}/v1beta/{nome}", timeout=_TIMEOUT_REQ)
            if not resp.ok:
                raise ErroGemini(_erro_http("File API (status) ", resp))
            arquivo = resp.json()
        if arquivo.get("state") != "ACTIVE":
            raise ErroGemini(f"Vídeo terminou no estado {arquivo.get('state')}")
        return arquivo

    def apagar_arquivo(self, arquivo: dict) -> None:
        """Melhor esforço: a File API apaga sozinha em 48 h de qualquer jeito."""
        try:
            self._sessao.delete(
                f"{_BASE}/v1beta/{arquivo['name']}", timeout=_TIMEOUT_REQ
            )
        except requests.RequestException:
            logger.warning("Não foi possível apagar %s da File API", arquivo["name"])

    # ------------------------------------------------------------ geração

    @staticmethod
    def _partes(resposta: dict) -> list[dict]:
        try:
            return resposta["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError) as exc:
            motivo = resposta.get("promptFeedback") or resposta.get("candidates")
            raise ErroGemini(f"Resposta sem conteúdo: {str(motivo)[:300]}") from exc

    def analisar_corte(
        self,
        video: Path,
        duracao: float,
        modelo: str,
        ganchos_recentes: list[str],
        modelo_reserva: str | None = None,
    ) -> ConteudoCorte:
        arquivo = self.enviar_arquivo(video)
        try:
            arquivo = self.aguardar_ativo(arquivo)
            corpo = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {
                                "fileData": {
                                    "mimeType": arquivo.get("mimeType", "video/mp4"),
                                    "fileUri": arquivo["uri"],
                                }
                            },
                            {
                                "text": _prompt_analise(
                                    video.stem, duracao, ganchos_recentes
                                )
                            },
                        ],
                    }
                ],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "responseSchema": _SCHEMA_RESPOSTA,
                    "temperature": 1.0,
                },
            }
            resposta, na_reserva = self._post_json(
                f"{_BASE}/v1beta/models/{modelo}:generateContent",
                corpo,
                timeout=_TIMEOUT_ANALISE,
                url_reserva=(
                    f"{_BASE}/v1beta/models/{modelo_reserva}:generateContent"
                    if modelo_reserva and modelo_reserva != modelo
                    else None
                ),
            )
            self.modelo_usado = modelo_reserva if na_reserva else modelo
            if na_reserva:
                logger.info("Análise feita pelo modelo reserva (%s)", modelo_reserva)
        finally:
            self.apagar_arquivo(arquivo)

        texto = "".join(
            p.get("text", "") for p in self._partes(resposta) if not p.get("thought")
        )
        try:
            conteudo = ConteudoCorte.model_validate(json.loads(texto))
        except (json.JSONDecodeError, ValueError) as exc:
            raise ErroGemini(f"JSON inválido do Gemini: {texto[:300]}") from exc

        # O modelo às vezes chuta um segundo fora do vídeo: traz para dentro.
        conteudo.segundo_frame = min(max(conteudo.segundo_frame, 0.0), duracao - 0.1)
        return conteudo

    def narrar(
        self, texto: str, voz: str, prompt_estilo: str, modelo: str, destino: Path
    ) -> float:
        """Gera a narração em `destino` (.wav) e devolve a duração em segundos.

        Os modelos de TTS mudaram de API: os 2.5 usam generateContent (estilo
        como prefixo do texto, áudio PCM cru); os 3.x usam a Interactions API
        (estilo em `speech_metadata`, que não é lido em voz alta, e WAV
        pronto). Escolhe pelo nome do modelo e, se o formato for recusado
        (400/404), tenta o outro uma vez."""
        formatos = [self._tts_interactions, self._tts_generate_content]
        if "2.5" in modelo:
            formatos.reverse()
        try:
            audio, mime = formatos[0](texto, voz, prompt_estilo.strip(), modelo)
        except ErroGemini as exc:
            if exc.status_http not in (400, 404):
                raise
            logger.warning("TTS recusou o formato (%s), tentando o outro", exc)
            audio, mime = formatos[1](texto, voz, prompt_estilo.strip(), modelo)
        return _gravar_wav(audio, mime, destino)

    def _tts_generate_content(
        self, texto: str, voz: str, estilo: str, modelo: str
    ) -> tuple[bytes, str]:
        estilo = estilo.rstrip(":").strip()
        fala = f"{estilo}: {texto}" if estilo else texto
        corpo = {
            "contents": [{"parts": [{"text": fala}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voz}}
                },
            },
        }
        resposta, _ = self._post_json(
            f"{_BASE}/v1beta/models/{modelo}:generateContent", corpo
        )
        partes = [p["inlineData"] for p in self._partes(resposta) if "inlineData" in p]
        audio = b"".join(base64.b64decode(p["data"]) for p in partes)
        return audio, (partes[0].get("mimeType", "") if partes else "")

    def _tts_interactions(
        self, texto: str, voz: str, estilo: str, modelo: str
    ) -> tuple[bytes, str]:
        item_texto: dict = {"type": "text", "text": texto}
        if estilo:
            item_texto["annotations"] = [{"type": "speech_metadata", "style": estilo}]
        corpo = {
            "model": modelo,
            "input": [{"type": "user_input", "content": [item_texto]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voz}]},
        }
        resposta, _ = self._post_json(f"{_BASE}/v1beta/interactions", corpo)
        pedacos = list(_dados_de_audio(resposta))
        audio = b"".join(base64.b64decode(d) for d, _ in pedacos)
        return audio, (pedacos[0][1] if pedacos else "")


def _dados_de_audio(no: object):
    """Percorre a resposta da Interactions API atrás dos blocos de áudio
    ({"data": <base64>, "mime_type": "audio/..."}), sem depender do caminho
    exato (steps[].content[]...)."""
    if isinstance(no, dict):
        mime = str(no.get("mime_type") or no.get("mimeType") or "")
        tipo = str(no.get("type", ""))
        if isinstance(no.get("data"), str) and ("audio" in mime or tipo == "audio"):
            yield no["data"], mime
            return
        for valor in no.values():
            yield from _dados_de_audio(valor)
    elif isinstance(no, list):
        for valor in no:
            yield from _dados_de_audio(valor)


def _gravar_wav(audio: bytes, mime: str, destino: Path) -> float:
    if not audio:
        raise ErroGemini("TTS não devolveu áudio")
    if audio[:4] == b"RIFF":  # já veio WAV com cabeçalho (modelos 3.x)
        destino.write_bytes(audio)
        with wave.open(str(destino), "rb") as wav:
            return wav.getnframes() / wav.getframerate()
    taxa = _taxa_do_mime(mime)  # PCM cru 16 bits mono (modelos 2.5)
    with wave.open(str(destino), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(taxa)
        wav.writeframes(audio)
    return len(audio) / (2 * taxa)


def _taxa_do_mime(mime: str) -> int:
    """'audio/L16;codec=pcm;rate=24000' -> 24000 (padrão 24 kHz)."""
    for pedaco in mime.split(";"):
        chave, _, valor = pedaco.strip().partition("=")
        if chave == "rate" and valor.isdigit():
            return int(valor)
    return _TTS_TAXA
