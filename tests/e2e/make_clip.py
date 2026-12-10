"""Write a silent WAV file: a <video> element plays it like any video, which is all the tests need."""
import sys
import wave

seconds = int(sys.argv[2]) if len(sys.argv) > 2 else 150
with wave.open(sys.argv[1], "wb") as clip:
    clip.setnchannels(1)
    clip.setsampwidth(1)
    clip.setframerate(8000)
    clip.writeframes(b"\x80" * (8000 * seconds))
