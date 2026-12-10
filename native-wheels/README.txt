The native engine for the Docker image.

`docker compose build` reads the astrodeck_native wheel from this
directory (or from the directory named by ASTRODECK_NATIVE_DIR) and installs it
into the image, then runs the engine probe. With no wheel for the build machine's
architecture the build stops and says so: there is no silent image without the
engine.

No release carries this wheel yet, so build it from this checkout on a Linux
machine of your architecture (x86_64 or aarch64):

    python packaging/build_native.py --out native-wheels

Its name starts with astrodeck_native- and its platform tag contains linux; put
exactly one such file here. When a release lists a wheel among its assets you
can download that instead. Do not commit wheels.

Details: docs/guide/install-docker.md.
