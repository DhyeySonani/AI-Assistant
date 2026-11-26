"""
Base transport interface for device connectivity.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from device_manager.models import DeviceRecord, TransportType


class BaseTransport(ABC):
    @property
    @abstractmethod
    def transport_type(self) -> TransportType:
        pass

    @abstractmethod
    def is_available(self) -> bool:
        """Check if local hardware / dependencies for this transport are available."""
        pass

    @abstractmethod
    def scan_devices(self) -> List[DeviceRecord]:
        """Scan and discover active or connected devices over this transport."""
        pass

    @abstractmethod
    def is_connected(self, device: DeviceRecord) -> bool:
        """Verify if the device is currently reachable over this transport."""
        pass

    @abstractmethod
    def send_command(self, device: DeviceRecord, command: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Send a structured command or raw payload to the target device."""
        pass
