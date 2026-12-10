# Middleware Foundation

This package is a small, dependency-free, in-process communication foundation.
It is inspired by ROS 2 concepts but is not ROS 2 and does not implement DDS.

## Minimal example

```python
from middleware import Executor, Node, QoSProfile, TopicBus


bus = TopicBus()
sensor = Node("sensor", bus)
consumer = Node("consumer", bus)
publisher = sensor.create_publisher("/demo/value", int)
received = []
consumer.create_subscription(
    "/demo/value", int, received.append, qos=QoSProfile(depth=1)
)
sensor.configure()
sensor.activate()
consumer.configure()
consumer.activate()
publisher.publish(42)
Executor(bus).spin_once()
assert received == [42]
```

## Constraints

- The executor creates no background threads.
- Subscriber queues are bounded; the default depth is one.
- Callbacks run on the thread calling `spin_once`.
- Message type is fixed per topic within a bus.
- The bus is process-local and does not serialize or transport remotely.
- QoS is a local queue policy, not a DDS delivery guarantee.
- Physical motor commands are not wired to this bus in this foundation.
