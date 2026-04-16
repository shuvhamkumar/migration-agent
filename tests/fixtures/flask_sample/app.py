"""
Sample Flask application — used as a migration fixture.
Demonstrates: routes, request parsing, jsonify, error handling, blueprints.
"""
from flask import Flask, jsonify, request, abort

app = Flask(__name__)

# In-memory store
_items: dict[int, dict] = {}
_next_id: int = 1


@app.route("/items", methods=["GET"])
def list_items():
    """Return all items."""
    return jsonify(list(_items.values()))


@app.route("/items/<int:item_id>", methods=["GET"])
def get_item(item_id: int):
    """Return a single item by ID."""
    item = _items.get(item_id)
    if item is None:
        abort(404)
    return jsonify(item)


@app.route("/items", methods=["POST"])
def create_item():
    """Create a new item."""
    global _next_id
    data = request.get_json()
    if not data or "name" not in data:
        abort(400)
    item = {"id": _next_id, "name": data["name"], "value": data.get("value", 0)}
    _items[_next_id] = item
    _next_id += 1
    return jsonify(item), 201


@app.route("/items/<int:item_id>", methods=["PUT"])
def update_item(item_id: int):
    """Update an existing item."""
    if item_id not in _items:
        abort(404)
    data = request.get_json()
    if not data:
        abort(400)
    _items[item_id].update(data)
    return jsonify(_items[item_id])


@app.route("/items/<int:item_id>", methods=["DELETE"])
def delete_item(item_id: int):
    """Delete an item."""
    if item_id not in _items:
        abort(404)
    del _items[item_id]
    return jsonify({"deleted": item_id})


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "count": len(_items)})


@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "not found"}), 404


@app.errorhandler(400)
def bad_request(e):
    return jsonify({"error": "bad request"}), 400


if __name__ == "__main__":
    app.run(debug=True)
