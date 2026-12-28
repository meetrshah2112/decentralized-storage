import socket


def get_local_addresses():
    """This computer's own IPv4 addresses, for LAN use."""

    addresses = set()

    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass

    # Finds the address of the default network route. No data is sent.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("8.8.8.8", 80))
            addresses.add(sock.getsockname()[0])
        except OSError:
            pass

    return sorted(addresses)
