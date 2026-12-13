"""Format shared by the NAS release endpoint and the art updater."""

import base64
import re
from dataclasses import dataclass

MAX_WHEEL = 32 * 1024 * 1024


def version_parts(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", value):
        raise ValueError("版本号需要采用主版本.次版本.修订号格式")
    return tuple(map(int, value.split(".")))


@dataclass(frozen=True)
class Release:
    version: str
    filename: str
    size: int
    sha256: str
    signature: str

    def __post_init__(self):
        version_parts(self.version)
        if (self.filename != f"imagegen_studio-{self.version}-py3-none-any.whl"
                or type(self.size) is not int or not 0 < self.size <= MAX_WHEEL
                or not isinstance(self.sha256, str) or not re.fullmatch("[0-9a-f]{64}", self.sha256)
                or not isinstance(self.signature, str) or len(self.signature) != 512
                or len(base64.b64decode(self.signature, validate=True)) != 384):
            raise ValueError("无效的 art 更新清单")

    def payload(self) -> bytes:
        return f"imagegen-studio\n{self.version}\n{self.size}\n{self.sha256}\n".encode("ascii")
