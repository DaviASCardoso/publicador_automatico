"""Montagem da abertura com ffmpeg.

Abertura = frame estático do corte com zoom crescendo durante a narração do
gancho e o texto de tela estilizado por cima (estilo e leve rotação
sorteados). Depois dela o corte segue normal, em 1080x1920, e no fim entra o
encerramento (ver encerramento.py). Se o total passar do limite do Shorts,
quem perde o final é o corte, nunca o encerramento.

Pensado para um servidor de 4 GB que divide a máquina com outros serviços:
- o texto é desenhado uma vez só em PNG pelo Pillow (não precisa de ffmpeg
  compilado com freetype, e rotação/contorno/caixa ficam fáceis);
- tudo sai numa única chamada de ffmpeg, com x264 "veryfast", número de
  threads limitado e prioridade baixa (`nice`), para não disputar CPU com o
  Home Assistant e o Jarvis.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

LARGURA = 1080
ALTURA = 1920
_ZOOM_EXTRA = 0.18  # zoom vai de 1.00 a 1.18 ao longo da abertura
_FOLGA_APOS_NARRACAO = 0.5  # segundos de respiro antes do corte começar
_CENTRO_TEXTO_Y = 0.28  # centro do texto a 28% da altura (longe da UI do Shorts)
_LARGURA_MAX_TEXTO = 900
_TIMEOUT_FFMPEG = 1800

# Anton (SIL OFL, ver fontes/OFL.txt) vai junto com o projeto para o texto ter
# a mesma cara no servidor e no PC; as outras são só reserva.
_FONTE_EMBUTIDA = str(Path(__file__).parent / "fontes" / "Anton-Regular.ttf")
_FONTES_CANDIDATAS = [
    _FONTE_EMBUTIDA,
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "C:/Windows/Fonts/impact.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


class ErroAbertura(Exception):
    pass


@dataclass(frozen=True)
class EstiloTexto:
    nome: str
    cor: str
    contorno: str | None = None
    largura_contorno: int = 0
    caixa: tuple[int, int, int, int] | None = None  # RGBA
    sombra: str | None = None
    maiusculas: bool = True


ESTILOS: list[EstiloTexto] = [
    EstiloTexto("branco_contorno", "#FFFFFF", "#000000", 10, sombra="#000000"),
    EstiloTexto("amarelo_contorno", "#FFD400", "#000000", 10, sombra="#000000"),
    EstiloTexto("verde_neon", "#B6FF00", "#0B0B0B", 9, sombra="#000000"),
    EstiloTexto("caixa_branca", "#111111", caixa=(255, 255, 255, 240)),
    EstiloTexto("caixa_vermelha", "#FFFFFF", caixa=(224, 30, 55, 240)),
    EstiloTexto("caixa_preta_amarelo", "#FFD400", caixa=(0, 0, 0, 190)),
]


@dataclass(frozen=True)
class Sorteio:
    estilo: EstiloTexto
    rotacao: float


def sortear(semente: str) -> Sorteio:
    """Estilo e rotação leve (entre 2° e 5°, para um lado ou outro). A
    semente inclui a data, então muda todo dia e é reprodutível no mesmo dia."""
    rng = random.Random(semente)
    angulo = rng.uniform(2.0, 5.0) * rng.choice([-1, 1])
    return Sorteio(rng.choice(ESTILOS), round(angulo, 1))


# --------------------------------------------------------------- ffprobe


@dataclass(frozen=True)
class InfoVideo:
    duracao: float
    largura: int
    altura: int
    fps: float
    tem_audio: bool


def ffmpeg_disponivel() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _fps(texto: str) -> float:
    try:
        num, _, den = texto.partition("/")
        valor = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 30.0
    # VFR ou valores estranhos: normaliza para 30.
    return round(valor, 3) if 20 <= valor <= 60 else 30.0


def sondar(video: Path) -> InfoVideo:
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,avg_frame_rate",
            str(video),
        ],
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    if proc.returncode != 0:
        raise ErroAbertura(f"ffprobe falhou: {proc.stderr.strip()[-500:]}")
    dados = json.loads(proc.stdout)
    streams = dados.get("streams", [])
    video_st = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_st is None:
        raise ErroAbertura("Arquivo sem trilha de vídeo")
    return InfoVideo(
        duracao=float(dados["format"]["duration"]),
        largura=int(video_st["width"]),
        altura=int(video_st["height"]),
        fps=_fps(video_st.get("avg_frame_rate", "30/1")),
        tem_audio=any(s.get("codec_type") == "audio" for s in streams),
    )


@dataclass(frozen=True)
class FimCorte:
    """Ponto em que o corte acaba, quando não é usado até o último quadro."""

    duracao: float
    limite_video: float  # quadros com pts abaixo disto entram
    limite_audio: float  # o que falta até `duracao` vira silêncio


@dataclass(frozen=True)
class Encerramento:
    video: Path  # já normalizado (1080x1920, fps do corte, 48 kHz estéreo)
    duracao: float


@dataclass(frozen=True)
class Abertura:
    frame_png: Path
    texto_png: Path
    narracao_wav: Path
    duracao_narracao: float


# ----------------------------------------------------------------- texto


def _carregar_fonte(caminho: str | None, tamanho: int) -> ImageFont.FreeTypeFont:
    candidatos = ([caminho] if caminho else []) + _FONTES_CANDIDATAS
    for c in candidatos:
        if c and Path(c).is_file():
            return ImageFont.truetype(c, tamanho)
    if caminho:
        logger.warning("Fonte %s não encontrada, usando a padrão do Pillow", caminho)
    return ImageFont.load_default(tamanho)


def _quebrar(texto: str, fonte: ImageFont.FreeTypeFont, largura_max: int) -> list[str]:
    linhas: list[str] = []
    atual = ""
    for palavra in texto.split():
        tentativa = f"{atual} {palavra}".strip()
        if not atual or fonte.getlength(tentativa) <= largura_max:
            atual = tentativa
        else:
            linhas.append(atual)
            atual = palavra
    if atual:
        linhas.append(atual)
    return linhas


def desenhar_texto(
    texto: str, sorteio: Sorteio, destino: Path, fonte_caminho: str | None = None
) -> None:
    """PNG transparente com o texto estilizado e já rotacionado."""
    estilo = sorteio.estilo
    texto = " ".join(texto.split())
    if estilo.maiusculas:
        texto = texto.upper()

    # Maior fonte em que o texto cabe em até 3 linhas.
    for tamanho in range(112, 47, -6):
        fonte = _carregar_fonte(fonte_caminho, tamanho)
        linhas = _quebrar(texto, fonte, _LARGURA_MAX_TEXTO)
        largo = max(fonte.getlength(linha) for linha in linhas)
        if len(linhas) <= 3 and largo <= _LARGURA_MAX_TEXTO:
            break

    contorno = estilo.largura_contorno
    ascendente, descendente = fonte.getmetrics()
    altura_linha = int((ascendente + descendente) * 0.92)
    pad_x = int(tamanho * 0.45) if estilo.caixa else contorno + 12
    pad_y = int(tamanho * 0.30) if estilo.caixa else contorno + 12
    larg_img = int(largo) + 2 * pad_x
    alt_img = altura_linha * len(linhas) + 2 * pad_y
    sombra_off = max(4, tamanho // 16) if estilo.sombra else 0

    img = Image.new("RGBA", (larg_img + sombra_off, alt_img + sombra_off), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if estilo.caixa:
        draw.rounded_rectangle(
            (0, 0, larg_img - 1, alt_img - 1),
            radius=int(tamanho * 0.28),
            fill=estilo.caixa,
        )
    for i, linha in enumerate(linhas):
        x = (larg_img - fonte.getlength(linha)) / 2
        y = pad_y + i * altura_linha
        if estilo.sombra:
            draw.text(
                (x + sombra_off, y + sombra_off), linha, font=fonte,
                fill=estilo.sombra, stroke_width=contorno, stroke_fill=estilo.sombra,
            )  # fmt: skip
        draw.text(
            (x, y), linha, font=fonte, fill=estilo.cor,
            stroke_width=contorno, stroke_fill=estilo.contorno,
        )  # fmt: skip

    img = img.rotate(sorteio.rotacao, resample=Image.Resampling.BICUBIC, expand=True)
    if img.width > LARGURA:  # rotação nunca pode estourar a largura do vídeo
        img = img.resize(
            (LARGURA, round(img.height * LARGURA / img.width)),
            Image.Resampling.LANCZOS,
        )
    img.save(destino)


# ---------------------------------------------------------------- ffmpeg

ENQUADRA = (
    f"scale={LARGURA}:{ALTURA}:force_original_aspect_ratio=decrease,"
    f"pad={LARGURA}:{ALTURA}:(ow-iw)/2:(oh-ih)/2,setsar=1"
)
AUDIO_PADRAO = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"


def _prefixo_baixa_prioridade() -> list[str]:
    if os.name == "posix" and shutil.which("nice"):
        return ["nice", "-n", "15"]
    return []


def rodar_ffmpeg(args: list[str]) -> str:
    """Roda o ffmpeg e devolve o stdout (vazio na maioria dos usos)."""
    cmd = [*_prefixo_baixa_prioridade(), "ffmpeg", "-hide_banner", "-nostdin",
           "-loglevel", "error", "-y", *args]  # fmt: skip
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=_TIMEOUT_FFMPEG
        )
    except subprocess.TimeoutExpired as exc:
        raise ErroAbertura("ffmpeg passou do tempo limite") from exc
    if proc.returncode != 0:
        raise ErroAbertura(f"ffmpeg falhou: {proc.stderr.strip()[-800:]}")
    return proc.stdout


def extrair_frame(video: Path, segundo: float, destino: Path) -> None:
    rodar_ffmpeg(
        [
            "-ss",
            f"{segundo:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            ENQUADRA,
            str(destino),
        ]  # fmt: skip
    )
    if not destino.exists():
        raise ErroAbertura(f"Nenhum frame extraído no segundo {segundo:.2f}")


def _trecho_abertura(
    abertura: Abertura, fps: float, n_frames: int, entradas: list[str]
) -> list[str]:
    """Entradas 0, 1 e 2 do ffmpeg; produz [av][aa]."""
    duracao = n_frames / fps
    with Image.open(abertura.texto_png) as t:
        alt_texto = t.height
    y_texto = max(40, round(ALTURA * _CENTRO_TEXTO_Y - alt_texto / 2))
    entradas += [
        "-i", str(abertura.frame_png),
        "-loop", "1", "-framerate", f"{fps}", "-t", f"{duracao:.3f}",
        "-i", str(abertura.texto_png),
        "-i", str(abertura.narracao_wav),
    ]  # fmt: skip
    # Upscale 2x antes do zoompan: sem isso o zoom "treme" (arredondamento
    # de pixel inteiro do zoompan).
    return [
        f"[0:v]scale={LARGURA * 2}:{ALTURA * 2},"
        f"zoompan=z='1+{_ZOOM_EXTRA}*on/{n_frames}'"
        ":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={n_frames}:s={LARGURA}x{ALTURA}:fps={fps},setsar=1[fundo]",
        "[1:v]format=rgba,fade=t=in:st=0:d=0.25:alpha=1[txt]",
        f"[fundo][txt]overlay=x=(W-w)/2:y={y_texto}:shortest=1,format=yuv420p[av]",
        f"[2:a]{AUDIO_PADRAO},apad,atrim=0:{duracao:.3f}[aa]",
    ]


def montar(
    video: Path,
    info: InfoVideo,
    saida: Path,
    duracao_maxima: float,
    threads: int,
    abertura: Abertura | None = None,
    fim: FimCorte | None = None,
    encerramento: Encerramento | None = None,
) -> float:
    """Gera `saida` ([abertura +] corte [+ encerramento]) numa única passada
    e devolve a duração final em segundos."""
    fps = info.fps
    entradas: list[str] = []
    filtro: list[str] = []
    trechos = ""
    dur_abertura = 0.0
    if abertura is not None:
        n_frames = max(
            1,
            math.ceil(round(abertura.duracao_narracao + _FOLGA_APOS_NARRACAO, 3) * fps),
        )
        dur_abertura = n_frames / fps
        filtro += _trecho_abertura(abertura, fps, n_frames, entradas)
        trechos += "[av][aa]"
    dur_encerramento = encerramento.duracao if encerramento else 0.0

    dur_corte = fim.duracao if fim else info.duracao
    disponivel = duracao_maxima - 0.1 - dur_abertura - dur_encerramento
    if dur_corte > disponivel:
        if disponivel < 1:
            raise ErroAbertura(
                "Abertura e encerramento não deixam espaço para o corte em "
                f"{duracao_maxima:.0f}s"
            )
        logger.warning(
            "Total de %.1fs passa do limite de %.0fs; o fim do corte será "
            "cortado em %.1fs",
            dur_abertura + dur_corte + dur_encerramento, duracao_maxima,
            dur_corte - disponivel,
        )  # fmt: skip
        dur_corte = disponivel
        fim = FimCorte(
            duracao=disponivel,
            limite_video=disponivel,
            limite_audio=min(disponivel, fim.limite_audio if fim else disponivel),
        )

    i_corte = entradas.count("-i")
    entradas += ["-i", str(video)]
    if info.tem_audio:
        audio_corte = f"[{i_corte}:a]"
    else:
        audio_corte = f"[{i_corte + 1}:a]"
        entradas += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    corta_video = f"trim=end={fim.limite_video:.6f}," if fim else ""
    if fim:
        # Fade mínimo só para o corte seco não estalar.
        fade = min(0.02, fim.limite_audio)
        corta_audio = (
            f",atrim=end={fim.limite_audio:.6f}"
            f",afade=t=out:st={fim.limite_audio - fade:.6f}:d={fade:.6f}"
            f",apad=whole_dur={dur_corte:.6f},atrim=end={dur_corte:.6f}"
        )
    elif not info.tem_audio:
        corta_audio = f",atrim=end={dur_corte:.6f}"
    else:
        corta_audio = ""
    filtro += [
        f"[{i_corte}:v]{corta_video}{ENQUADRA},fps={fps},format=yuv420p[cv]",
        f"{audio_corte}{AUDIO_PADRAO}{corta_audio}[ca]",
    ]
    trechos += "[cv][ca]"

    if encerramento is not None:
        i_enc = entradas.count("-i")
        entradas += ["-i", str(encerramento.video)]
        filtro += [
            f"[{i_enc}:v]setsar=1,fps={fps},format=yuv420p[ev]",
            f"[{i_enc}:a]{AUDIO_PADRAO}[ea]",
        ]
        trechos += "[ev][ea]"

    n_trechos = trechos.count("[") // 2
    filtro.append(f"{trechos}concat=n={n_trechos}:v=1:a=1[ov][oa]")
    rodar_ffmpeg([
        *entradas,
        "-filter_complex", ";".join(filtro),
        "-filter_complex_threads", str(threads),
        "-map", "[ov]", "-map", "[oa]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-profile:v", "high", "-pix_fmt", "yuv420p", "-threads", str(threads),
        "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart",
        str(saida),
    ])  # fmt: skip
    return dur_abertura + dur_corte + dur_encerramento
