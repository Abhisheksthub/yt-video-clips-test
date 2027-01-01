# Segmentation model

`selfie_segmenter.tflite` is the MediaPipe Selfie Segmenter (float16), from Google's MediaPipe model bucket:

https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/latest/selfie_segmenter.tflite

MediaPipe is Apache License 2.0. The model segments a person from the background. ReelForge uses it only when the optional `mediapipe` package is installed. Without it, cutout effects are skipped and the rest of the edit still renders.

Do not install `mediapipe` in a way that replaces `opencv-python-headless` with OpenCV 5. If pip pulls `opencv-contrib-python`, reinstall the pinned headless OpenCV from `requirements.txt`.
