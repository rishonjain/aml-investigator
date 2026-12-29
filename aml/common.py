import json
import os
import time
from functools import wraps

import psycopg
from confluent_kafka import Consumer, KafkaError, KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import Histogram, start_http_server

KAFKA = {"bootstrap.servers": "kafka:9092"}
tracer = trace.get_tracer("aml")  # does nothing until setup_tracing() finds somewhere to send spans
QUEUE_DELAY = Histogram("aml_queue_delay_seconds", "From a message being sent to a service picking it up",
                        ["topic"], buckets=(.01, .05, .1, .5, 1, 5, 15, 60, 300, 900))


def setup_tracing(service):
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


def serve_metrics():
    """Publish this service's numbers for Prometheus."""
    start_http_server(9200)


def carrier():
    """The current trace context, to hand to whatever runs next."""
    headers = {}
    propagate.inject(headers)
    return headers


def traced_tool(mcp):
    """Like mcp.tool(), but each call's span joins the investigator's trace."""
    def register(function):
        @wraps(function)
        def run(*args, **kwargs):
            request = mcp.get_context().request_context.request
            parent = propagate.extract(request.headers if request else {})
            with tracer.start_as_current_span(f"tool {function.__name__}", context=parent):
                return function(*args, **kwargs)
        mcp.tool()(run)
        return function
    return register


def db():
    return psycopg.connect("host=postgres dbname=aml user=postgres")


def ensure_topic(name):
    admin = AdminClient(KAFKA)  # must stay referenced until the result arrives
    try:
        admin.create_topics([NewTopic(name, 1, 1)])[name].result()
    except KafkaException as e:
        if e.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
            raise


def publish(producer, topic, *objs):
    """Send messages and raise unless Kafka confirms them all."""
    failed = []
    for obj in objs:
        with tracer.start_as_current_span(f"send {topic}"):
            producer.produce(topic, json.dumps(obj), headers=list(carrier().items()),
                             on_delivery=lambda err, _: err and failed.append(err))
        producer.poll(0)
    if producer.flush(30) or failed:
        raise RuntimeError(f"publish to {topic} failed: {failed}")


def producer():
    return Producer(KAFKA)


def consume(topic, group, handle):
    """Commit only after handle() returns, so a crash redelivers the message."""
    ensure_topic(topic)
    consumer = Consumer(KAFKA | {
        "group.id": group, "auto.offset.reset": "earliest",
        "enable.auto.commit": False, "max.poll.interval.ms": 900_000,
    })
    consumer.subscribe([topic])
    while True:
        msg = consumer.poll(1.0)
        if msg is None:
            continue
        if msg.error():
            print("kafka:", msg.error())
            continue
        QUEUE_DELAY.labels(topic).observe(max(time.time() - msg.timestamp()[1] / 1000, 0))
        sent = {key: value.decode() for key, value in msg.headers() or []}
        with tracer.start_as_current_span(f"process {topic}", context=propagate.extract(sent)):
            handle(json.loads(msg.value()))
        consumer.commit(msg, asynchronous=False)
