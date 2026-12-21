"""Prepara o que vai ser publicado: título, legenda e o vídeo com abertura.

Fluxo na hora da postagem:
1. Gemini assiste ao corte e devolve título, legenda, gancho, texto de tela e
   o segundo do frame (uma chamada só).
2. Gemini TTS narra o gancho.
3. ffmpeg monta a abertura e junta com o corte.

Qualquer falha em qualquer etapa (sem chave, cota estourada, rede, ffmpeg...)
cai no modo de segurança: publica o corte original, sem abertura, com o título
tirado do nome do arquivo (sem "_") e a legenda fixa de legenda.txt. O erro
vai para o log e para o JSON em postados/ — a publicação do dia nunca é
perdida por causa da IA.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from publicador import abertura, paths
from publicador.config import AppConfig
from publicador.gemini import ErroGemini, GeminiClient

logger = logging.getLogger(__name__)

_TZ_SAO_PAULO = ZoneInfo("America/Sao_Paulo")
_GANCHOS_LEMBRADOS = 20


@dataclass
class Publicacao:
    video: Path  # o arquivo que vai ser enviado às plataformas
    titulo: str
    legenda: str
    metadados: dict = field(default_factory=dict)  # vira o JSON em postados/


def titulo_do_arquivo(video: Path) -> str:
    return " ".join(video.stem.replace("_", "").split())


def ler_chave_api(caminho: Path = paths.GEMINI_API_KEY_PATH) -> str:
    chave = os.environ.get("GEMINI_API_KEY", "").strip()
    if chave:
        return chave
    try:
        chave = caminho.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ErroGemini(f"Chave da Gemini API não encontrada em {caminho}") from exc
    if not chave:
        raise ErroGemini(f"Arquivo da chave da Gemini API está vazio: {caminho}")
    return chave


def _ganchos_recentes() -> list[str]:
    try:
        linhas = paths.GANCHOS_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    ganchos = []
    for linha in linhas[-_GANCHOS_LEMBRADOS:]:
        try:
            ganchos.append(json.loads(linha)["gancho"])
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return ganchos


def _lembrar_gancho(gancho: str, arquivo: str) -> None:
    try:
        paths.GANCHOS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with paths.GANCHOS_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"gancho": gancho, "arquivo": arquivo},
                               ensure_ascii=False) + "\n")  # fmt: skip
    except OSError:
        logger.warning("Não foi possível gravar o histórico de ganchos")


def _legenda_final(especifica: str, fixa: str, anexar_fixa: bool) -> str:
    if anexar_fixa and fixa.strip():
        return f"{especifica.strip()}\n\n{fixa.strip()}"
    return especifica.strip()


def publicacao_sem_abertura(
    video: Path, legenda_fixa: str, erro: str | None
) -> Publicacao:
    titulo = titulo_do_arquivo(video)
    return Publicacao(
        video=video,
        titulo=titulo,
        legenda=legenda_fixa,
        metadados={
            "titulo": titulo,
            "legenda": legenda_fixa,
            "gancho": None,
            "texto_tela": None,
            "segundo_frame": None,
            "abertura": False,
            "erro": erro,
        },
    )


def preparar(
    video: Path,
    config: AppConfig,
    legenda_fixa: str,
    pasta_tmp: Path,
    chave_api: str | None = None,
) -> Publicacao:
    """Nunca levanta exceção: em qualquer falha devolve a publicação sem
    abertura (e registra o erro)."""
    if not config.abertura_ativa:
        logger.info("abertura_ativa=false: publicando %s sem abertura", video.name)
        return publicacao_sem_abertura(video, legenda_fixa, None)

    try:
        return _preparar_com_abertura(
            video, config, legenda_fixa, pasta_tmp, chave_api or ler_chave_api()
        )
    except (ErroGemini, abertura.ErroAbertura) as exc:
        erro = f"{type(exc).__name__}: {exc}"
        logger.error(
            "Abertura com IA falhou para %s, publicando sem abertura: %s",
            video.name, erro,
        )  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - modo de segurança cobre tudo
        erro = f"{type(exc).__name__}: {exc}"
        logger.exception(
            "Erro inesperado na abertura de %s, publicando sem abertura", video.name
        )
    return publicacao_sem_abertura(video, legenda_fixa, erro)


def _preparar_com_abertura(
    video: Path,
    config: AppConfig,
    legenda_fixa: str,
    pasta_tmp: Path,
    chave_api: str,
) -> Publicacao:
    if not abertura.ffmpeg_disponivel():
        raise abertura.ErroAbertura(
            "ffmpeg/ffprobe não instalados (apt install ffmpeg)"
        )

    pasta_tmp.mkdir(parents=True, exist_ok=True)
    info = abertura.sondar(video)
    cliente = GeminiClient(chave_api)

    logger.info("Enviando %s ao Gemini (%s)", video.name, config.gemini_modelo)
    conteudo = cliente.analisar_corte(
        video, info.duracao, config.gemini_modelo, _ganchos_recentes()
    )
    logger.info(
        "Gemini: título=%r gancho=%r texto=%r segundo=%.2f",
        conteudo.titulo, conteudo.gancho, conteudo.texto_tela, conteudo.segundo_frame,
    )  # fmt: skip

    narracao = pasta_tmp / "narracao.wav"
    dur_narracao = cliente.narrar(
        conteudo.gancho,
        voz=config.tts_voz,
        prompt_estilo=config.tts_prompt_estilo,
        modelo=config.gemini_modelo_tts,
        destino=narracao,
    )
    logger.info("Narração gerada (%s, %.1fs)", config.tts_voz, dur_narracao)
    if dur_narracao > 15:
        raise ErroGemini(f"Narração longa demais ({dur_narracao:.1f}s) para abertura")

    hoje = datetime.now(_TZ_SAO_PAULO).date().isoformat()
    sorteio = abertura.sortear(f"{hoje}|{video.name}")
    frame = pasta_tmp / "frame.png"
    texto = pasta_tmp / "texto.png"
    saida = pasta_tmp / video.name
    abertura.extrair_frame(video, conteudo.segundo_frame, frame)
    abertura.desenhar_texto(conteudo.texto_tela, sorteio, texto, config.fonte_texto)
    duracao_final = abertura.montar(
        video, info, frame, texto, narracao, dur_narracao, saida,
        duracao_maxima=config.duracao_maxima_segundos,
        threads=config.ffmpeg_threads,
    )  # fmt: skip
    logger.info(
        "Abertura montada: estilo=%s rotação=%.1f° duração final=%.1fs",
        sorteio.estilo.nome, sorteio.rotacao, duracao_final,
    )  # fmt: skip

    _lembrar_gancho(conteudo.gancho, video.name)
    legenda = _legenda_final(conteudo.legenda, legenda_fixa, config.anexar_legenda_fixa)
    return Publicacao(
        video=saida,
        titulo=conteudo.titulo,
        legenda=legenda,
        metadados={
            "titulo": conteudo.titulo,
            "legenda": legenda,
            "gancho": conteudo.gancho,
            "texto_tela": conteudo.texto_tela,
            "segundo_frame": conteudo.segundo_frame,
            "abertura": True,
            "estilo": sorteio.estilo.nome,
            "rotacao": sorteio.rotacao,
            "voz": config.tts_voz,
            "modelo": config.gemini_modelo,
            "duracao_final": round(duracao_final, 2),
            "erro": None,
        },
    )
