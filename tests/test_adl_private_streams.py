import unittest
from unittest.mock import Mock, patch

from src.exchanges.binance.binance_futures_myorder import BinanceFuturesMyOrder
from src.exchanges.upbit.upbit_databank import UpbitMyOrder


class AdlPrivateStreamsTest(unittest.TestCase):
    def test_usdm_private_route_and_shared_key_are_kept_separate(self):
        rest = Mock()
        rest.create_listen_key.return_value = "fixture-key"
        with patch("src.exchanges.binance.binance_futures_myorder.websocket") as websocket:
            stream = BinanceFuturesMyOrder(rest, delete_listen_key=False)
            stream.connect()
            websocket.create_connection.assert_called_once_with(
                "wss://fstream.binance.com/private/ws/fixture-key", timeout=10.0,
            )
            websocket.create_connection.return_value.recv.return_value = ""
            with self.assertRaises(ConnectionError):
                stream.recv_once()
            stream.close()
            stream._connect()
        rest.create_listen_key.assert_called_once()
        rest.close_listen_key.assert_not_called()

    def test_upbit_orders_and_assets_use_one_subscription(self):
        stream = object.__new__(UpbitMyOrder)
        stream.send_request = Mock()
        stream.subscribe_my_order(include_assets=True)
        stream.send_request.assert_called_once_with([{"type": "myOrder"}, {"type": "myAsset"}], format_type="DEFAULT")
