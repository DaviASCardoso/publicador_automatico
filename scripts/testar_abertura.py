"""Ensaio da abertura com IA, sem publicar nada.

Roda exatamente o que o daemon faz na hora da postagem (Gemini -> TTS ->
ffmpeg), com o config.json e o legenda.txt de verdade, e grava o vídeo final
e o JSON numa pasta de saída. Não envia ao YouTube/TikTok, não move nem apaga
nada de "a postar" (o vídeo é só lido) e não mexe no ledger nem no estado.

Uso (no servidor):
    cd /opt/publicador/app
    sudo -u publicador .venv/bin/python scripts/testar_abertura.py \
        "/srv/publicador/a postar/ALGUM CORTE.mp4" --saida /srv/publicador/teste

O resultado aparece em P:\\teste no Windows. Gasta 1 chamada do Gemini e 1 do
TTS da cota grátis do dia.
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from publicador import conteudo, paths  # noqa: E402
from publicador.config import AppConfig, load_config  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("video", type=Path)
    parser.add_argument("--saida", type=Path, default=Path("teste_abertura"))
    parser.add_argument("--config", type=Path, default=paths.CONFIG_PATH)
    parser.add_argument("--legenda", type=Path, default=paths.LEGENDA_PATH)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not args.video.is_file():
        print(f"ERRO: vídeo não encontrado: {args.video}", file=sys.stderr)
        return 1

    config = load_config(args.config) if args.config.exists() else None
    if config is None:
        print(f"(usando config padrão; {args.config} ausente ou inválido)")
        config = AppConfig(horarios_publicacao=["18:00"])
    config = config.model_copy(update={"abertura_ativa": True})
    try:
        legenda_fixa = args.legenda.read_text(encoding="utf-8")
    except OSError:
        legenda_fixa = ""

    args.saida.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        # Ensaio não entra no histórico de ganchos usado em produção.
        paths.GANCHOS_PATH = tmp_path / "ganchos.jsonl"
        pub = conteudo.preparar(args.video, config, legenda_fixa, tmp_path / "work")
        video_saida = args.saida / args.video.name
        if pub.video != args.video:
            shutil.move(str(pub.video), video_saida)
        (args.saida / (args.video.name + ".json")).write_text(
            json.dumps(pub.metadados, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    print("\n" + json.dumps(pub.metadados, ensure_ascii=False, indent=2))
    if pub.metadados.get("abertura"):
        print(f"\nOK: vídeo com abertura em {video_saida}")
        return 0
    print("\nFALHOU: o daemon publicaria sem abertura (veja o erro acima).")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
