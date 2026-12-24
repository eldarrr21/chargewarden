"""The interface every hardware backend implements."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from chargewarden.policy import ChargeMode


class BackendError(Exception):
    """The hardware could not be read or set."""


@dataclass(frozen=True)
class Status:
    """What the hardware reports.

    `mode` is None when the raw value does not say whether charging is allowed.
    """

    mode: ChargeMode | None
    raw: str


class Backend(ABC):
    name: str

    @abstractmethod
    def is_supported(self) -> bool:
        """Whether this backend may be used on this machine. Must not raise."""

    @abstractmethod
    def get_status(self) -> Status:
        """Read the current mode. Raises BackendError."""

    @abstractmethod
    def apply(self, mode: ChargeMode) -> None:
        """Set the mode. Raises BackendError."""
