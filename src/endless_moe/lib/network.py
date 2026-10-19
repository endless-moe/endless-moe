"""Client addresses grouped by who controls them."""

from ipaddress import IPv6Address, IPv6Network, ip_address

# the usual end-site allocation: one client typically controls a whole /64
IPV6_CLIENT_PREFIX = 64


def client_network(host: str) -> str:
    """
    Return the network a client at `host` is identified by.

    An IPv4 address is its own network, as is an IPv4-mapped IPv6 address; other IPv6
    addresses are grouped by their /64. A `host` that isn't an IP address is returned as is.
    """
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(IPv6Network((address, IPV6_CLIENT_PREFIX), strict=False))
    return str(address)
