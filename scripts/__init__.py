# Makes `scripts.ai.*` imports work from the API process.
import os

# OpenCV prints a harmless warning for every face check. Real errors still show.
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
