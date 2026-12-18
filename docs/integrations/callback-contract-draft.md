# TopUpNet Callback Contract

The implementation contract is now documented in [topupnet-callback.md](topupnet-callback.md). The contract uses signed JSON callbacks, a five-minute timestamp window, a unique callback ID, and durable duplicate receipts. Payment state changes are delegated to the existing payment outcome service. Team B should review the payment lifecycle integration and team C should review the mock/consumer boundary before final merge.
