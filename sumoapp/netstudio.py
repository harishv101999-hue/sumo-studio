"""The network editor (SUMO Net Studio page) as a Streamlit component.

The page in netstudio_web/index.html draws the network on a canvas, lets the user move junctions, bend links,
split, connect, draw and merge, and sends its edits back as netconvert patch files plus a few actions that
need the full network (break a junction into link ends, merge junction groups). The app stores them as
base edits and rebuilds the network, which goes back to the page."""
import base64
import gzip
import os

import streamlit as st
import streamlit.components.v1 as components

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "netstudio_web")
_component = components.declare_component("sumo_net_studio", path=_DIR)


@st.cache_data(max_entries=4, show_spinner=False)
def _encoded(path, mtime):
    with open(path, "rb") as f:
        data = f.read()
    return base64.b64encode(gzip.compress(data, 6)).decode("ascii")


def token(net_path):
    return "%s:%d" % (os.path.basename(net_path), int(os.path.getmtime(net_path) * 1000))


def editor(net_path, key, height=760, ack_seq=0, error=None, message=None, msg_token=0, select=None, n_edits=0,
           send_net=True):
    """Show the editor. Returns the page's last message ({"seq", "actions": [...], "sel": {...}}) or None.
    The network itself (several MB) is sent only with send_net; the page asks for it when it lacks it."""
    mt = os.path.getmtime(net_path)
    return _component(net=_encoded(net_path, mt) if send_net else None, net_token=token(net_path),
                      net_name=os.path.basename(net_path), height=int(height), ack_seq=int(ack_seq or 0),
                      error=error, message=message, msg_token=int(msg_token or 0), select=select,
                      n_edits=int(n_edits), key=key, default=None)
