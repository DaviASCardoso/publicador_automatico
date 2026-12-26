"""Ensaio do encerramento (pedido de inscrição), sem publicar e sem Gemini.

Tira a tela final do Vizard, se houver, e cola o vídeo de encerramento, com o
mesmo código que o daemon usa. Os cortes são só lidos: nada é enviado, movido
ou apagado, e ledger, estado e cota do Gemini não são tocados.

Uso (no servidor):
    cd /opt/publicador/app
    sudo -u publicador .venv/bin/python scripts/testar_encerramento.py \
        "/srv/publicador/a postar/ALGUM CORTE.mp4" --saida /srv/publicador/teste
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
    parser.add_argument("videos", type=Path, nargs="+")
    parser.add_argument("--saida", type=Path, default=Path("teste_encerramento"))
    parser.add_argument("--config", type=Path, default=paths.CONFIG_PATH)
    parser.add_argument("--encerramento", help="usa este vídeo em vez do config")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    config = load_config(args.config) if args.config.exists() else None
    if config is None:
        print(f"(usando config padrão; {args.config} ausente ou inválido)")
        config = AppConfig(horarios_publicacao=["18:00"])
    mudancas: dict = {"abertura_ativa": False}
    if args.encerramento:
        mudancas["video_encerramento"] = args.encerramento
    config = config.model_copy(update=mudancas)

    args.saida.mkdir(parents=True, exist_ok=True)
    falhas = 0
    for video in args.videos:
        if not video.is_file():
            print(f"ERRO: vídeo não encontrado: {video}", file=sys.stderr)
            falhas += 1
            continue
        destino = args.saida / f"{video.stem} (encerramento).mp4"
        with tempfile.TemporaryDirectory() as tmp:
            pub = conteudo.preparar(video, config, "", Path(tmp) / "work")
            if pub.video != video:
                shutil.move(str(pub.video), destino)
        print(json.dumps(pub.metadados, ensure_ascii=False, indent=2))
        if pub.metadados["encerramento"]:
            print(f"OK: {destino}\n")
        else:
            print("FALHOU: o daemon publicaria sem encerramento (veja acima).\n")
            falhas += 1
    return 1 if falhas else 0


if __name__ == "__main__":
    raise SystemExit(main())
