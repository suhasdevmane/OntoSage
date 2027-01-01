# The way to a model server that can only be reached through SSH. See docs/MODELS.md.
FROM alpine:3.22
RUN apk add --no-cache openssh-client
COPY tunnel.sh /tunnel.sh
ENTRYPOINT ["sh", "/tunnel.sh"]
