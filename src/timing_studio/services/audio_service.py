"""Non-blocking audio feedback cues for timing crossings."""

from __future__ import annotations

import threading

from timing_studio.domain.models import AudioConfig

try:
    import winsound
except ImportError:  # pragma: no cover - non-Windows fallback
    winsound = None


class AudioService:
    """Plays short non-blocking audio beeps without stalling the CV pipeline."""

    def play_crossing_cue(self, is_registered: bool, audio_cfg: AudioConfig) -> None:
        """Play a distinct beep for registered vs unknown markers."""
        if not audio_cfg.beep_enabled or winsound is None:
            return
        freq = (
            int(audio_cfg.registered_freq_hz)
            if is_registered
            else int(audio_cfg.unknown_freq_hz)
        )
        freq = max(37, min(32767, freq))
        dur = max(20, min(2000, int(audio_cfg.beep_duration_ms)))

        def _beep() -> None:
            try:
                winsound.Beep(freq, dur)
            except Exception:
                pass

        threading.Thread(target=_beep, daemon=True).start()
