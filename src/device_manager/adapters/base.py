"""
Base Platform Adapter Interface for Operating System-Specific Unlocking and Management.
"""

from abc import ABC, abstractmethod
import time
from typing import Any, Dict, Optional, Tuple

from device_manager.models import DeviceRecord, LockSecurityType, LockState, Platform, UnlockResult, UnlockStrategy


class BasePlatformAdapter(ABC):
    @property
    @abstractmethod
    def platform(self) -> Platform:
        pass

    @abstractmethod
    def detect_lock_state(self, device: DeviceRecord, transports: Dict[str, Any]) -> LockState:
        """Inspect device to verify whether screen is off, locked, or unlocked."""
        pass

    @abstractmethod
    def unlock(
        self,
        device: DeviceRecord,
        vault_secret: Optional[str],
        cred_type: str,
        transports: Dict[str, Any],
        allow_hid: bool = True,
        interactive_prompt: Optional[Any] = None,
    ) -> UnlockResult:
        """Execute the appropriate unlocking sequence respecting OS security boundaries."""
        pass

    @abstractmethod
    def lock(self, device: DeviceRecord, transports: Dict[str, Any]) -> bool:
        """Put the device into locked / secure screen state."""
        pass
