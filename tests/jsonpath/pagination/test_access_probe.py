"""Verify that resuming does not revisit subtrees that an earlier page finished."""

from jsonpath_ng import find_page
from jsonpath_ng import PageReceipt


class TrackedDict(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads = 0
        self.item_reads = 0

    def __getitem__(self, key):
        self.reads += 1
        return super().__getitem__(key)

    def get(self, key, default=None):
        self.reads += 1
        return super().get(key, default)

    def items(self):
        self.item_reads += 1
        return super().items()

    def values(self):
        self.item_reads += 1
        return super().values()

    def keys(self):
        self.item_reads += 1
        return super().keys()

    def __iter__(self):
        self.item_reads += 1
        return super().__iter__()


class TrackedList(list):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reads = 0
        self.item_reads = 0

    def __getitem__(self, index):
        self.reads += 1
        return super().__getitem__(index)

    def __len__(self):
        self.item_reads += 1
        return super().__len__()

    def __iter__(self):
        self.item_reads += 1
        return super().__iter__()


def make_orders(*order_ids, name):
    orders = TrackedList()
    for order_id in order_ids:
        orders.append(TrackedDict({"id": order_id, "name": name}))
    return orders


def test_previously_finished_subtrees_are_not_rescanned():
    first = make_orders(7, 7, name="first")
    second = make_orders(7, 7, name="second")
    third = make_orders(7, 7, name="third")
    data = TrackedList([first, second, third])
    first_children = list(first)

    path = __import__("jsonpath_ng").parse("$..id")
    page = find_page(path, data, page_size=4)
    assert [match.value for match in page] == [7, 7, 7, 7]

    # The page above ends in the middle of `second`'s last order, so only
    # `first` is guaranteed to be a finished subtree.
    before = (
        first.reads,
        first.item_reads,
        [(order.reads, order.item_reads) for order in first_children],
    )

    receipt = PageReceipt.from_json(page.receipt.to_json())
    next_page = find_page(path, data, page_size=2, receipt=receipt)

    assert [match.value for match in next_page] == [7, 7]
    assert str(next_page[0].full_path) == "[2].[0].id"
    assert (
        first.reads,
        first.item_reads,
        [(order.reads, order.item_reads) for order in first_children],
    ) == before
