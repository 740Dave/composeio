"""Composer MCP server.

Lets an agent drive the Composer app (the ComposeUX visual design
application) through the same bus controls a human uses. Each instance serves
ONE named bus (env BUS_ID). The agent never touches MQTT directly -- this
server is the bridge.

See: spec/09-composeio-intelligence-mcp-server.smd
"""

__version__ = "0.1.0"
