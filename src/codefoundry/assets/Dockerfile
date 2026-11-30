FROM python:3.12.12-bookworm@sha256:c0abd0758831ad99b7a29e0c1a875da9c4abb9a2e3f21e2eeb585dbcadfb6cd0
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
RUN useradd --create-home --uid 10001 worker && mkdir /repo && chown worker:worker /repo
COPY --chmod=0444 requirements.lock /tmp/requirements.lock
RUN python -m pip install --require-hashes -r /tmp/requirements.lock
COPY --chmod=0444 source.pack base_commit /snapshot/
WORKDIR /repo
USER worker
ENV HOME=/home/worker PATH=/home/worker/.local/bin:$PATH
RUN --network=none git init -q && git index-pack --stdin < /snapshot/source.pack && cat /snapshot/base_commit > .git/shallow && git checkout -q --detach "$(cat /snapshot/base_commit)" && test "$(git rev-parse HEAD)" = "$(cat /snapshot/base_commit)"
RUN --network=none python -m pip wheel --no-deps --no-build-isolation --wheel-dir /tmp/wheel . && python -m pip install --user --no-deps --no-build-isolation -e .
