#!/usr/bin/env python3
"""
Declare the host name of BASE_URL as the container itself in /etc/hosts (see docker-start.sh).
The client and the jobs call BASE_URL: this way they reach the nginx of the container directly, and
the server sees them as localhost. Through the public address of the VM, they would be denied (403).
"""
from urllib.parse import urlparse

from opus_config import CommonSettings


def main():
    hostname = urlparse(CommonSettings().BASE_URL).hostname
    hosts_entry = f"127.0.0.1 {hostname}"
    with open("/etc/hosts", "r+") as f:
        if hosts_entry not in f.read().splitlines():
            f.write(f"\n{hosts_entry}\n")


if __name__ == "__main__":
    main()
