FROM debian:bookworm-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends gcc-arm-none-eabi libnewlib-arm-none-eabi make git python3 python3-crcmod >/dev/null
RUN git config --system --add safe.directory /src
WORKDIR /src
