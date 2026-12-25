"""Turn a wanted state into the assignments to send, in the order the printer needs.

The password stays a `Secret` all the way: its parts are `Secret` objects until the job bytes
are built, so no repr, message or log of the plan can show it.
"""

from collections.abc import Mapping

from brother_label_wifi import fields
from brother_label_wifi.codecs import Value
from brother_label_wifi.pjl import Assignment
from brother_label_wifi.secret import Secret
from brother_label_wifi.security import Security, SecurityTable
from brother_label_wifi.snapshot import Change, diff

_UNKNOWN = "unknown"  # prefix of a value the printer reported but this tool does not know
_STATIC = "static"
_STATIC_IPV4_REQUIRED = 3  # address, mask and gateway must be known for a static address
_STATIC_DNS_REQUIRED = 1  # at least the first DNS server must be known for static DNS
_WIFI_KEYS = frozenset({"wifi.ssid", "wifi.security"})  # the encryption follows the security kind
NODE_NAME_KEY = "node_name"  # sent on its own, never in the frame: see `node_name_assignments`
_IPV4_ADDRESSING = ("ipv4.address", "ipv4.netmask", "ipv4.gateway")
_DNS_SERVERS = ("ipv4.dns1", "ipv4.dns2")
_IPV6_KEYS = (
    "ipv6.enabled",
    "ipv6.preferred",
    "ipv6.static_enabled",
    "ipv6.static_address",
    "ipv6.dns1",
    "ipv6.dns2",
)


class PasswordRequired(Exception):
    """A password is needed for the wanted Wi-Fi network but none was given."""


def build_assignments(
    current: Mapping[str, Value],
    target: Mapping[str, Value],
    table: SecurityTable,
    password: Secret | None,
) -> list[Assignment]:
    """Return the assignments that bring the printer from ``current`` to ``target``.

    Empty if nothing changes and no password is given. Otherwise the list starts with the radio
    switched off and ends with the apply command; the password parts come right before it.
    Target values that are None or start with ``unknown`` are never written. The node name is
    never part of it: `node_name_assignments` gives it, to be sent on its own.

    ``target`` must be a full target: the current values plus the changes. Static IPv4 settings,
    for instance, need address, mask and gateway present in it, not only the ones that change.
    """
    plan = _Plan(current, target)
    wifi = plan.wifi_changed() or password is not None
    network = _network_block(plan)
    if not (wifi or network):
        return []
    body: list[Assignment] = [(fields.RADIO, "0")]
    if wifi:
        if plan.wifi_changed() and password is None and _needs_password(table, plan):
            raise PasswordRequired("A password is needed for this network")
        body += _wifi_block(plan, table)
    body += network
    if wifi and password is not None and _needs_password(table, plan):
        body += _password_parts(password)
    return [*body, (fields.APPLY, "1")]


def node_name_assignments(
    current: Mapping[str, Value], target: Mapping[str, Value]
) -> list[Assignment]:
    """The new node name, to be sent as a job of its own; empty if there is none to write.

    The printer saves the node name only when it restarts, and a radio restart reloads the saved
    one. The frame of `build_assignments` ends in a radio restart, so a node name sent in it or
    before it is lost; it is sent after the frame and saved by a restart of the printer.
    """
    plan = _Plan(current, target)
    if not plan.changed(NODE_NAME_KEY):
        return []
    return _encoded(NODE_NAME_KEY, target[NODE_NAME_KEY])


def planned_changes(
    current: Mapping[str, Value], target: Mapping[str, Value], password: bool = False
) -> list[Change]:
    """The differences between ``current`` and ``target`` that `build_assignments` writes.

    A difference in a value the printer supplies itself (the address under DHCP, DNS servers under
    automatic DNS, the encryption derived from the security kind) is not written, so it is not
    listed. ``password`` says that a password is set, which rewrites the whole Wi-Fi block.
    """
    plan = _Plan(current, target)
    keys = _network_keys(plan)
    if plan.wifi_changed() or password:
        keys |= _WIFI_KEYS
    return [change for change in diff(current, target) if change.key in keys]


def restart_advised(changes: list[Change]) -> bool:
    """Whether a restart is advised: the printer fetches DHCP values only when it starts.

    True if the IPv4 method or the DNS method is among the changes.
    """
    return any(change.key in ("ipv4.method", "ipv4.dns_method") for change in changes)


class _Plan:
    """The wanted value of each key (falling back to the current one) and what changes."""

    def __init__(self, current: Mapping[str, Value], target: Mapping[str, Value]) -> None:
        self.current = current
        self.target = target

    def known(self, key: str) -> bool:
        """Whether the target holds a value that may be written for ``key``."""
        return usable(self.target.get(key))

    def changed(self, key: str) -> bool:
        """Whether ``key`` has a writable target value that differs from the current one."""
        return self.known(key) and self.target[key] != self.current.get(key)

    def value(self, key: str) -> Value:
        """The wanted value if there is one, else the current one."""
        return self.target[key] if self.known(key) else self.current.get(key)

    def wifi_changed(self) -> bool:
        """Whether the network name or the security kind changes."""
        return self.changed("wifi.ssid") or self.changed("wifi.security")


def usable(value: Value) -> bool:
    """Whether a value may be written: not None and not an ``unknown`` marker."""
    return value is not None and not (isinstance(value, str) and value.startswith(_UNKNOWN))


def _security(plan: _Plan, table: SecurityTable) -> Security:
    """The wanted security kind; ValueError (without values) if the table cannot encode it."""
    value = plan.value("wifi.security")
    kind = next((kind for kind in table.encode if kind == value), None)
    if kind is None:
        raise ValueError("This security kind is not supported by the printer")
    return kind


def _needs_password(table: SecurityTable, plan: _Plan) -> bool:
    """Whether the wanted security kind needs a password."""
    return _security(plan, table).needs_password


def _encoded(key: str, value: Value) -> list[Assignment]:
    """One assignment per line of the encoded value of field ``key``."""
    item = fields.field(key)
    return [(item.number, part) for part in item.codec.encode(value)]


def _wifi_block(plan: _Plan, table: SecurityTable) -> list[Assignment]:
    """Interface, network name, mode, authentication and encryption, in this order."""
    auth, encryption = table.encode[_security(plan, table)]
    return [
        (fields.WIFI_INTERFACE, "1"),
        *_encoded("wifi.ssid", _ssid(plan)),
        (fields.COMM_MODE, "1"),
        (fields.AUTH, str(auth)),
        (fields.INNER_AUTH, "0"),
        (fields.field("wifi.encryption").number, str(encryption)),
    ]


def _ssid(plan: _Plan) -> Value:
    """The wanted network name; ValueError if there is none."""
    ssid = plan.value("wifi.ssid")
    if not usable(ssid):
        raise ValueError("The network name is unknown")
    return ssid


def _password_parts(password: Secret) -> list[Assignment]:
    """The password as hex lines, each wrapped in a `Secret`."""
    codec = fields.field("wifi.password").codec
    return [(fields.field("wifi.password").number, Secret(part)) for part in codec.encode(password)]


def _network_keys(plan: _Plan) -> set[str]:
    """The IPv4, DNS, node name and IPv6 keys that are written."""
    keys = set(_group_keys(plan, "ipv4.method", _IPV4_ADDRESSING))
    keys |= set(_group_keys(plan, "ipv4.dns_method", _DNS_SERVERS))
    keys |= set(_simple_keys(plan))
    if plan.changed(NODE_NAME_KEY):
        keys.add(NODE_NAME_KEY)
    return keys


def _simple_keys(plan: _Plan) -> list[str]:
    """IPv6 keys that change, in write order."""
    return [key for key in _IPV6_KEYS if plan.changed(key)]


def _network_block(plan: _Plan) -> list[Assignment]:
    """IPv4, DNS and IPv6 assignments, only for what changes."""
    result = _method_group(plan, "ipv4.method", _IPV4_ADDRESSING, required=_STATIC_IPV4_REQUIRED)
    result += _method_group(plan, "ipv4.dns_method", _DNS_SERVERS, required=_STATIC_DNS_REQUIRED)
    for key in _simple_keys(plan):
        result += _encoded(key, plan.target[key])
    return result


def _group_keys(plan: _Plan, method_key: str, detail_keys: tuple[str, ...]) -> list[str]:
    """The method and, if it is static, its known detail keys; empty if nothing changes."""
    static = plan.value(method_key) == _STATIC
    if not (plan.changed(method_key) or (static and any(plan.changed(k) for k in detail_keys))):
        return []
    return [method_key, *(k for k in detail_keys if static and plan.known(k))]


def _method_group(
    plan: _Plan, method_key: str, detail_keys: tuple[str, ...], required: int
) -> list[Assignment]:
    """The method, plus its detail values if the method is static, only if anything changed.

    The first ``required`` detail values must be known in the target; ValueError names the
    missing keys.
    """
    keys = _group_keys(plan, method_key, detail_keys)
    if not keys:
        return []
    result = _encoded(method_key, plan.value(method_key))
    if plan.value(method_key) == _STATIC:
        missing = [k for k in detail_keys[:required] if not plan.known(k)]
        if missing:
            raise ValueError(f"Static settings need a value for: {', '.join(missing)}")
        for key in keys[1:]:
            result += _encoded(key, plan.target[key])
    return result
