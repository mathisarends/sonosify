from xml.etree import ElementTree


def element_text(root: ElementTree.Element, name: str) -> str:
    element = find_element(root, name)
    return "" if element is None or element.text is None else element.text.strip()


def find_element(root: ElementTree.Element, name: str) -> ElementTree.Element | None:
    for element in root.iter():
        if local_name(element.tag) == name:
            return element
    return None


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def int_or_none(value: str | None) -> int | None:
    if value is None or not value.isdigit():
        return None
    return int(value)


def parse_headers(raw: str) -> tuple[str, dict[str, str]]:
    lines = raw.splitlines()
    start_line = lines[0] if lines else ""
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        headers[key.strip().casefold()] = value.strip()
    return start_line, headers
