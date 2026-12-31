"""
exe.py — Tek dosyalık sürümün giriş noktası (bkz. scripts/build_exe.py).

  MailTestOtomasyon.exe                      # arayüzü açar
  MailTestOtomasyon.exe --no-browser         # tarayıcıyı açmadan
  MailTestOtomasyon.exe test --sandbox ...   # main.py'nin seçenekleriyle komut satırı

Arayüz, testleri başlatırken de exe'yi "test" ile çağırır.
"""
from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import sys
import webbrowser

import paths


def run_tests() -> None:
    """main.py'yi ayarların durduğu klasörde çalıştırır."""
    folder = paths.data_dir()
    os.environ["DATA_DIR"] = str(folder)
    os.chdir(folder)
    sys.argv = [paths.COMMAND, *sys.argv[2:]]
    import main
    main.main()


def _open_copy(port: int, instance: str) -> bool:
    """Bu porttaki program, aynı veri klasörünü kullanan açık bir kopya mı?"""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/api/health")
        return json.loads(connection.getresponse().read(4096)).get("instance") == instance
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def serve(browser: bool) -> None:
    from werkzeug.serving import make_server

    import app
    first = int(os.environ.get("PORT") or app.DEFAULT_PORT)
    host = os.environ.get("HOST") or "127.0.0.1"
    for port in range(first, first + app.PORT_TRIES):
        address = f"http://127.0.0.1:{port}"
        if app.port_is_free(host, port):
            break
        if _open_copy(port, app.INSTANCE):
            print(f"Program zaten açık: {address}")
            if browser:
                webbrowser.open(address)
            return
    else:
        raise OSError(f"{first}–{first + app.PORT_TRIES - 1} arasında boş port yok")

    logging.getLogger("werkzeug").setLevel(logging.ERROR)      # her istek için satır yazmasın
    server = make_server(host, port, app.app, threaded=True)
    print(f"\n  Adres               : {address}\n  Ayarlar ve raporlar : {app.DATA_DIR}\n"
          "\n  Kapatmak için bu pencereyi kapatın.\n", flush=True)
    if browser:
        webbrowser.open(address)
    server.serve_forever()


def main() -> None:
    if sys.argv[1:2] == ["test"]:
        return run_tests()
    parser = argparse.ArgumentParser(description="Mail Test Otomasyon", epilog=f"Komut satırından koşmak için: {paths.COMMAND} --help")
    parser.add_argument("--no-browser", action="store_true", help="Tarayıcıyı kendiliğinden açma")
    args = parser.parse_args()
    try:
        serve(browser=not args.no_browser)
    except KeyboardInterrupt:
        pass
    except Exception as e:  # noqa: BLE001 — pencere kapanmadan hata okunabilsin
        logging.exception("Program açılamadı")
        print(f"\n  Program açılamadı: {e}")
        if sys.stdin and sys.stdin.isatty():
            input("  Kapatmak için Enter'a basın.")
        sys.exit(1)


if __name__ == "__main__":
    main()
