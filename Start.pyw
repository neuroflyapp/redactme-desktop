from pathlib import Path
import sys


def deny_network(event, _):
    if event in {
        "socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
        "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto",
    }:
        raise PermissionError("RedactMe verwendet keine Netzwerkverbindung.")


if __name__ == "__main__":
    sys.addaudithook(deny_network)
    if len(sys.argv) == 3 and sys.argv[1] == "--pruefen":
        from redactme.verify import verify

        sys.exit(verify(Path(sys.argv[2])))
    else:
        from redactme.gui import main

        main()
