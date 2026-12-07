import time
from websockets.sync.client import connect
from websockets.exceptions import WebSocketException

URL = "wss://inline-dans-oldest-cartoon.trycloudflare.com"

try:
    while True:
        try:
            print("Connecting...", flush=True)

            with connect(URL) as ws:
                print("Connected!", flush=True)

                while True:
                    print(ws.recv(), flush=True)

        except (WebSocketException, OSError, TimeoutError) as e:
            print(f"Connection lost: {e}")
            print("Reconnecting in 1 second...")
            time.sleep(1)

except KeyboardInterrupt:
    print("\nClient stopped.")