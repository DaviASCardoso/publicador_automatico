"""Encerramento: tira a tela final do Vizard e prepara o vídeo de inscrição.

Os cortes do Vizard terminam numa tela quase preta com o logo deles; os do
Opus Clip terminam numa cena normal. Metadados e resolução podem mudar, então
o que decide é a imagem: se o último quadro é escuro (YAVG abaixo de
`_YAVG_ESCURO`), o corte acaba no primeiro quadro desse trecho escuro final.

A junção em si é feita em `abertura.montar`, numa única passada de ffmpeg.
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from publicador.abertura import (
    AUDIO_PADRAO,
    ENQUADRA,
    Encerramento,
    ErroAbertura,
    FimCorte,
    InfoVideo,
    rodar_ffmpeg,
    sondar,
)

logger = logging.getLogger(__name__)

# Vizard medido: 16 a 27,4 no trecho final. Opus mais escuro da fila: 48.
_YAVG_ESCURO = 30.0
_JANELA_FINAL = 10.0  # só os últimos segundos são analisados
# O som do logo do Vizard começa até 25 ms ANTES da tela escura (medido em 10
# cortes; varia por causa dos blocos do AAC). O áudio para um pouco antes e o
# resto vira silêncio, para não sobrar nada do som deles.
_MARGEM_AUDIO = 0.040
_DURACAO_MAX_ENCERRAMENTO = 30.0

_QUADRO_RE = re.compile(r"pts_time:\s*(-?[\d.]+)\s+lavfi\.signalstats\.YAVG=([\d.]+)")


def achar_tela_final(video: Path, info: InfoVideo) -> FimCorte | None:
    """Onde o corte deve acabar, ou None se ele não termina em tela escura."""
    # Alinhado à grade de quadros, para o pts não ser arredondado na busca.
    inicio = max(0, int((info.duracao - _JANELA_FINAL) * info.fps)) / info.fps
    saida = rodar_ffmpeg([
        "-ss", f"{inicio:.6f}", "-i", str(video), "-an",
        # Reduzir antes não muda a média de brilho (diferença < 0,1) e deixa a
        # medição umas 4x mais leve.
        "-vf", "scale=iw/4:-2:flags=area,signalstats,"
        "metadata=print:key=lavfi.signalstats.YAVG:file=-",
        "-f", "null", "-",
    ])  # fmt: skip
    quadros = [(float(t), float(y)) for t, y in _QUADRO_RE.findall(saida)]
    if not quadros:
        raise ErroAbertura("Nenhum quadro lido no final do corte")

    n = len(quadros)
    while n > 0 and quadros[n - 1][1] < _YAVG_ESCURO:
        n -= 1
    if n == len(quadros):
        return None
    if n == 0:
        # Vídeo escuro de verdade, não a tela curta do Vizard: não mexe.
        logger.warning(
            "%s é escuro em todos os últimos %.0fs; não parece a tela do "
            "Vizard, nada foi cortado",
            video.name, info.duracao - inicio,
        )  # fmt: skip
        return None

    # Entre o último quadro bom e o primeiro escuro, e longe do meio exato:
    # nenhum arredondamento do ffmpeg deixa entrar um escuro nem perde o bom.
    primeiro_escuro = inicio + quadros[n][0]
    ultimo_bom = inicio + quadros[n - 1][0]
    return FimCorte(
        duracao=primeiro_escuro,
        limite_video=ultimo_bom + 0.75 * (primeiro_escuro - ultimo_bom),
        limite_audio=max(0.0, primeiro_escuro - _MARGEM_AUDIO),
    )


def _duracao_trilha_video(arquivo: Path) -> float | None:
    """Duração só da trilha de vídeo (a do arquivo inclui o áudio)."""
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=duration", "-of", "csv=p=0", str(arquivo),
        ],
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    try:
        return float(proc.stdout.strip().strip(","))
    except ValueError:  # contêiner que não informa (mkv, webm)
        return None


def normalizar(origem: Path, destino: Path, fps: float, threads: int) -> Encerramento:
    """Converte o encerramento para o formato do vídeo final (1080x1920, fps
    do corte, 48 kHz estéreo). `destino` deve ser .mov ou .mp4, que informam a
    duração de cada trilha. Lê o arquivo compartilhado uma vez só, então
    trocá-lo durante a montagem não atrapalha."""
    if not origem.is_file():
        raise ErroAbertura(f"Vídeo de encerramento não encontrado: {origem}")
    info = sondar(origem)
    esperada = _duracao_trilha_video(origem) or info.duracao
    if esperada > _DURACAO_MAX_ENCERRAMENTO:
        raise ErroAbertura(
            f"Encerramento de {esperada:.0f}s é longo demais "
            f"(máximo {_DURACAO_MAX_ENCERRAMENTO:.0f}s): {origem}"
        )

    entradas = ["-i", str(origem)]
    if not info.tem_audio:
        entradas += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    audio = "[0:a]" if info.tem_audio else "[1:a]"
    dur = f"{esperada:.3f}"
    rodar_ffmpeg([
        *entradas,
        "-filter_complex",
        f"[0:v]{ENQUADRA},fps={fps},format=yuv420p[v];"
        f"{audio}{AUDIO_PADRAO},apad=whole_dur={dur},atrim=0:{dur}[a]",
        "-map", "[v]", "-map", "[a]",
        # Intermediário quase sem perda; o arquivo final é codificado depois.
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
        "-threads", str(threads), "-c:a", "pcm_s16le",
        str(destino),
    ])  # fmt: skip

    # O ffmpeg "dá certo" com arquivo copiado pela metade e entrega só um
    # pedaço da imagem, com o áudio completado por silêncio.
    pronta = _duracao_trilha_video(destino)
    if pronta is None or abs(pronta - esperada) > 0.5:
        raise ErroAbertura(
            f"Encerramento incompleto ou corrompido: {pronta or 0:.1f}s de "
            f"{esperada:.1f}s ({origem})"
        )
    return Encerramento(destino, pronta)
