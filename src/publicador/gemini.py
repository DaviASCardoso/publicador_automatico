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
_TIMEOUT_UPLOAD = 600
_ESPERA_PROCESSAMENTO_MAX = 300
_TENTATIVAS = 3

# Formato de áudio que o Gemini TTS devolve: PCM 16 bits, mono, 24 kHz.
_TTS_TAXA = 24000


class ErroGemini(Exception):
    pass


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

    # ---------------------------------------------------------------- HTTP

    def _post_json(self, url: str, corpo: dict) -> dict:
        """POST com até 3 tentativas para 429/5xx (o plano grátis devolve 503
        "overloaded" com alguma frequência)."""
        ultimo_erro = ""
        for tentativa in range(1, _TENTATIVAS + 1):
            try:
                resp = self._sessao.post(url, json=corpo, timeout=_TIMEOUT_REQ)
            except requests.RequestException as exc:
                ultimo_erro = f"erro de rede: {exc}"
            else:
                if resp.ok:
                    return resp.json()
                ultimo_erro = _erro_http("", resp)
                if resp.status_code != 429 and resp.status_code < 500:
                    break
            if tentativa < _TENTATIVAS:
                espera = 20 * tentativa
                logger.warning(
                    "Gemini falhou (%s), tentando de novo em %ds",
                    ultimo_erro[:200],
                    espera,
                )
                time.sleep(espera)
        raise ErroGemini(ultimo_erro)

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
            resposta = self._post_json(
                f"{_BASE}/v1beta/models/{modelo}:generateContent", corpo
            )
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
        """Gera a narração em `destino` (.wav) e devolve a duração em segundos."""
        estilo = prompt_estilo.strip().rstrip(":").strip()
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
        resposta = self._post_json(
            f"{_BASE}/v1beta/models/{modelo}:generateContent", corpo
        )
        partes_audio = [
            p["inlineData"] for p in self._partes(resposta) if "inlineData" in p
        ]
        pcm = b"".join(base64.b64decode(p["data"]) for p in partes_audio)
        if not pcm:
            raise ErroGemini("TTS não devolveu áudio")
        taxa = _taxa_do_mime(partes_audio[0].get("mimeType", ""))

        with wave.open(str(destino), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(taxa)
            wav.writeframes(pcm)
        return len(pcm) / (2 * taxa)


def _taxa_do_mime(mime: str) -> int:
    """'audio/L16;codec=pcm;rate=24000' -> 24000 (padrão 24 kHz)."""
    for pedaco in mime.split(";"):
        chave, _, valor = pedaco.strip().partition("=")
        if chave == "rate" and valor.isdigit():
            return int(valor)
    return _TTS_TAXA
