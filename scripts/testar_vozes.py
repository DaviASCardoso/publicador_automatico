"""Gera a mesma frase em várias vozes do Gemini TTS para escolher de ouvido.

Uso (no servidor):
    cd /opt/publicador/app
    sudo -u publicador .venv/bin/python scripts/testar_vozes.py \
        --saida "/srv/publicador/vozes"

Depois é só abrir P:\\vozes no Windows e ouvir os .wav. A voz escolhida vai em
"tts_voz" no config.json (e o estilo em "tts_prompt_estilo").

No PC Windows também funciona, com a chave na variável de ambiente:
    $env:GEMINI_API_KEY = "sua-chave"
    uv run python scripts/testar_vozes.py --saida vozes

Vozes prontas do Gemini TTS (todas falam português; o adjetivo é o que o
Google usa para descrever cada uma):
    Zephyr (clara), Puck (animada), Charon (informativa), Kore (firme),
    Fenrir (empolgada), Leda (jovem), Orus (firme), Aoede (leve),
    Callirrhoe (tranquila), Autonoe (clara), Enceladus (sussurrada),
    Iapetus (nítida), Umbriel (tranquila), Algieba (suave), Despina (suave),
    Erinome (nítida), Algenib (rouca), Rasalgethi (informativa),
    Laomedeia (animada), Achernar (macia), Alnilam (firme), Schedar (estável),
    Gacrux (madura), Pulcherrima (direta), Achird (amigável),
    Zubenelgenubi (casual), Vindemiatrix (gentil), Sadachbia (vibrante),
    Sadaltager (experiente), Sulafat (calorosa)
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from publicador.config import AppConfig  # noqa: E402
from publicador.conteudo import ler_chave_api  # noqa: E402
from publicador.gemini import ErroGemini, GeminiClient  # noqa: E402

_VOZES_PADRAO = ["Fenrir", "Puck", "Orus", "Sadachbia", "Algenib"]
_FRASE_PADRAO = "Ele treina há vinte anos e nunca contou isso pra ninguém."
# O plano grátis do TTS aceita poucas requisições por minuto: espaçar evita 429.
_INTERVALO_SEGUNDOS = 21


def main() -> int:
    padrao = AppConfig(horarios_publicacao=["18:00"])
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--frase", default=_FRASE_PADRAO)
    parser.add_argument("--vozes", nargs="+", default=_VOZES_PADRAO)
    parser.add_argument("--estilo", default=padrao.tts_prompt_estilo)
    parser.add_argument("--modelo", default=padrao.gemini_modelo_tts)
    parser.add_argument("--saida", type=Path, default=Path("vozes"))
    args = parser.parse_args()

    try:
        cliente = GeminiClient(ler_chave_api())
    except ErroGemini as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    args.saida.mkdir(parents=True, exist_ok=True)
    print(f'Frase: "{args.frase}"\nEstilo: "{args.estilo}"\nModelo: {args.modelo}\n')
    falhas = 0
    for i, voz in enumerate(args.vozes):
        if i:
            time.sleep(_INTERVALO_SEGUNDOS)
        destino = args.saida / f"{i + 1:02d}_{voz}.wav"
        try:
            duracao = cliente.narrar(args.frase, voz, args.estilo, args.modelo, destino)
        except ErroGemini as exc:
            falhas += 1
            print(f"  {voz:<12} FALHOU: {exc}")
            continue
        print(f"  {voz:<12} {duracao:4.1f}s  -> {destino}")

    if falhas == len(args.vozes):
        return 1
    print('\nOuça os arquivos e coloque a escolhida em "tts_voz" no config.json.')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
