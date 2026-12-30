"""Voxwire: self-hostable real-time voice AI calls over WebRTC."""

__version__ = "0.7.0"

from voxwire.client import VoxwireClient, VoxwireError, verify_signature

__all__ = ["VoxwireClient", "VoxwireError", "verify_signature", "__version__"]
