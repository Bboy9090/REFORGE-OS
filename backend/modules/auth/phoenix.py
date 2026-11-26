"""
Phoenix Key - Authentication System
Secret gesture/sequence authentication for Bobby's Workshop

SECURITY NOTE (fixed 2026-11-25): this defaulted to the literal string
"PHOENIX_RISES_2025" when no sequence was supplied -- hardcoded in a public
repo, so it was never actually secret. It's also disconnected from the real
access gate: nothing in sonic/ghost/pandora checks a Phoenix token before
granting access (they only check the Trapdoor passcode, see
backend/modules/auth/trapdoor.py), so this subsystem wasn't gating anything
in practice. Fixed the hardcoded value anyway: an unset sequence is now
generated once and persisted to an owner-only local file, the same pattern
used for the Trapdoor passcode.
"""

import os
import secrets
import hashlib
import time
from typing import Optional, Dict
from datetime import datetime, timedelta

DEFAULT_SEQUENCE_PATH = os.path.expanduser("~/.reforge-os/phoenix_sequence")


def _default_sequence(path: str = DEFAULT_SEQUENCE_PATH) -> str:
    """Load or generate the default Phoenix sequence, persisted locally.
    Never a hardcoded literal -- see the module docstring."""
    if os.path.exists(path):
        mode = os.stat(path).st_mode
        if mode & 0o077:
            raise RuntimeError(f"{path} is readable by other users; run: chmod 600 {path}")
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read().strip()

    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    value = secrets.token_urlsafe(24)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(value)
    return value


class PhoenixKeyAuth:
    """Phoenix Key authentication manager"""

    def __init__(self, secret_sequence: Optional[str] = None):
        """
        Initialize Phoenix Key system

        Args:
            secret_sequence: Secret sequence (default: load/generate a
                per-install one, never a hardcoded literal)
        """
        self.secret_sequence = secret_sequence or _default_sequence()
        self.sessions: Dict[str, Dict] = {}
        self.session_timeout = timedelta(hours=2)  # 2 hour timeout
    
    def generate_token(self, user_id: Optional[str] = None) -> str:
        """
        Generate authentication token
        
        Args:
            user_id: Optional user identifier
            
        Returns:
            Authentication token
        """
        token_data = f"{secrets.token_urlsafe(32)}_{int(time.time())}"
        token_hash = hashlib.sha256(token_data.encode()).hexdigest()
        
        # Store session
        self.sessions[token_hash] = {
            "created": datetime.now(),
            "last_activity": datetime.now(),
            "user_id": user_id,
            "authenticated": True
        }
        
        return token_hash
    
    def validate_token(self, token: str) -> bool:
        """
        Validate authentication token
        
        Args:
            token: Token to validate
            
        Returns:
            True if valid
        """
        if token not in self.sessions:
            return False
        
        session = self.sessions[token]
        
        # Check timeout
        if datetime.now() - session["last_activity"] > self.session_timeout:
            del self.sessions[token]
            return False
        
        # Update last activity
        session["last_activity"] = datetime.now()
        
        return session.get("authenticated", False)
    
    def validate_sequence(self, sequence: str) -> bool:
        """
        Validate secret sequence
        
        Args:
            sequence: Sequence to validate
            
        Returns:
            True if matches secret sequence
        """
        # Hash comparison for security
        provided_hash = hashlib.sha256(sequence.encode()).hexdigest()
        secret_hash = hashlib.sha256(self.secret_sequence.encode()).hexdigest()
        
        return provided_hash == secret_hash
    
    def revoke_token(self, token: str):
        """Revoke authentication token"""
        if token in self.sessions:
            del self.sessions[token]
    
    def cleanup_expired(self):
        """Remove expired sessions"""
        now = datetime.now()
        expired = [
            token for token, session in self.sessions.items()
            if now - session["last_activity"] > self.session_timeout
        ]
        for token in expired:
            del self.sessions[token]


# Global instance
_phoenix_auth: Optional[PhoenixKeyAuth] = None


def get_phoenix_auth() -> PhoenixKeyAuth:
    """Get or create global Phoenix Key instance"""
    global _phoenix_auth
    if _phoenix_auth is None:
        _phoenix_auth = PhoenixKeyAuth()
    return _phoenix_auth
