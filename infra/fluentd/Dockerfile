FROM fluent/fluentd:v1.16-debian-1

USER root

RUN gem install fluent-plugin-elasticsearch --no-document && \
    gem install fluent-plugin-multi-format-parser --no-document && \
    gem install fluent-plugin-record-modifier --no-document

USER fluent
