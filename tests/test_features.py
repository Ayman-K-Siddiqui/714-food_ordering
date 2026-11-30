"""Coverage for every customer and staff feature in the Flask app."""
from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import oracledb
from werkzeug.security import generate_password_hash

import app as application
import unittest


CUSTOMER = (42, "user@example.com", "Hasan", "customer", None)
STAFF = (42, "staff@example.com", "Staff", "staff", 2)
CREATED = datetime(2026, 11, 16, 18, 0, 0)


class FeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = generate_password_hash("test-password")

    def setUp(self):
        application.app.config.update(TESTING=True, SECRET_KEY="test-key")
        self.client = application.app.test_client()
        self.query = patch("app.query_rows").start()
        self.addCleanup(patch.stopall)
        self.query.return_value = []
        self.connection = patch("app.get_connection").start()
        self.cursor = self.connection.return_value.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = (0,)
        self.cursor.rowcount = 1

    def post(self, path, data=None):
        with self.client.session_transaction() as sess:
            sess["csrf_token"] = "test-csrf"
        return self.client.post(path, data={"csrf_token": "test-csrf", **(data or {})})

    def login_customer(self):
        self.query.return_value = [(42, self.password_hash, "customer")]
        return self.post("/login", {"email": "user@example.com", "password": "test-password"})

    def as_customer(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 42
        self.query.return_value = [CUSTOMER]

    def as_staff(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 42
        self.query.return_value = [STAFF]


class AuthFeatureTests(FeatureTests):
    def test_login_page_renders(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Log in", response.data)

    def test_register_page_renders(self):
        response = self.client.get("/register")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"first_name", response.data)

    def test_register_requires_email_and_password(self):
        response = self.post("/register", {"first_name": "A"})
        self.assertIn(b"Email and password are required", response.data)

    def test_register_duplicate_email(self):
        with patch("app.create_user", side_effect=oracledb.IntegrityError("dup")):
            response = self.post("/register", {"email": "user@example.com", "password": "x"})
        self.assertIn(b"already exists", response.data)

    def test_register_database_failure(self):
        with patch("app.create_user", side_effect=oracledb.DatabaseError("x")):
            response = self.post("/register", {"email": "user@example.com", "password": "x"})
        self.assertIn(b"Could not create your account", response.data)

    def test_register_strips_email(self):
        with patch("app.create_user") as create:
            self.post("/register", {"email": "  a@b.com  ", "password": "secret", "first_name": "A"})
        self.assertEqual(create.call_args.kwargs["email"], "a@b.com")

    def test_login_get_when_already_signed_in_redirects_home(self):
        self.as_customer()
        self.assertEqual(self.client.get("/login").location, "/")

    def test_logout_clears_session_and_returns_home(self):
        self.login_customer()
        response = self.post("/logout")
        self.assertEqual(response.location, "/")
        with self.client.session_transaction() as sess:
            self.assertNotIn("user_id", sess)

    def test_csrf_required_on_mutating_routes(self):
        paths = (
            "/add_to_cart",
            "/checkout",
            "/cart/update",
            "/cart/remove",
            "/kitchen/1/status",
            "/kitchen/menu",
            "/kitchen/menu/7",
            "/kitchen/menu/7/visibility",
            "/orders/1/review",
            "/orders/1/review/delete",
        )
        for path in paths:
            self.assertEqual(self.client.post(path).status_code, 400, path)


class SearchAndMenuFeatureTests(FeatureTests):
    def test_home_search_by_name_only(self):
        self.query.side_effect = [[("Pizza",)], [(2, "Pizza Palace", "456 Queen St")]]
        response = self.client.get("/?q=Palace")
        sql, params = self.query.call_args.args
        self.assertIn("LOWER(r.name) LIKE :pattern", sql)
        self.assertNotIn("LOWER(m.category) = :category", sql)
        self.assertEqual(params["pattern"], "%palace%")
        self.assertIn(b"Pizza Palace", response.data)

    def test_home_filter_by_category_only(self):
        self.query.side_effect = [[("Sushi",)], [(4, "Sushi Garden", "22 Harbour Ave")]]
        self.client.get("/?category=Sushi")
        sql, params = self.query.call_args.args
        self.assertIn("LOWER(m.category) = :category", sql)
        self.assertNotIn("LIKE :pattern", sql)
        self.assertEqual(params["category"], "sushi")

    def test_home_search_no_matches(self):
        self.query.side_effect = [[("Pizza",)], []]
        response = self.client.get("/?q=zzzz")
        self.assertIn(b"No restaurants match that search", response.data)

    def test_customer_menu_hides_unavailable_items(self):
        self.query.side_effect = [
            [(1, "Burger Joint", "123 Main St")],
            [(1, "Cheeseburger", "Beef", Decimal("9.99"), "Burgers")],
        ]
        self.client.get("/restaurants/1/menu")
        sql = self.query.call_args.args[0]
        self.assertIn("is_available = 1", sql)

    def test_menu_groups_items_by_category(self):
        self.query.side_effect = [
            [(1, "Burger Joint", "123 Main St")],
            [
                (1, "Cheeseburger", "Beef", Decimal("9.99"), "Burgers"),
                (2, "Cola", "Fountain", Decimal("1.99"), "Drinks"),
            ],
        ]
        response = self.client.get("/restaurants/1/menu")
        burgers_at = response.data.find(b"Burgers")
        drinks_at = response.data.find(b"Drinks")
        self.assertGreater(burgers_at, 0)
        self.assertGreater(drinks_at, burgers_at)

    def test_menu_database_failure_is_503(self):
        self.query.side_effect = oracledb.DatabaseError("secret")
        response = self.client.get("/restaurants/1/menu")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"secret", response.data)

    def test_group_by_category_uses_other_when_missing(self):
        grouped = application.group_by_category([
            {"category": None, "name": "Mystery"},
            {"category": "Sides", "name": "Fries"},
        ])
        self.assertIn("Other", grouped)
        self.assertEqual(grouped["Sides"][0]["name"], "Fries")


class CartFeatureTests(FeatureTests):
    def test_cart_page_requires_login(self):
        self.assertEqual(self.client.get("/cart").location, "/login")
        self.assertEqual(self.post("/checkout").location, "/login")
        self.assertEqual(self.post("/cart/update", {"item_id": "1", "quantity": "2"}).location, "/login")
        self.assertEqual(self.post("/cart/remove", {"item_id": "1"}).location, "/login")

    def test_cart_page_lists_items_and_total(self):
        self.as_customer()
        self.query.side_effect = [
            [CUSTOMER],
            [(7, "Pizza", Decimal("12.99"), 2, 2, "Pizza Palace")],
        ]
        response = self.client.get("/cart")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Pizza", response.data)
        self.assertIn(b"Pizza Palace", response.data)
        self.assertIn(b"25.98", response.data)

    def test_empty_cart_page(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], []]
        response = self.client.get("/cart")
        self.assertEqual(response.status_code, 200)

    def test_cart_page_database_failure(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], oracledb.DatabaseError("x")]
        self.assertEqual(self.client.get("/cart").status_code, 503)

    def test_add_to_cart_rejects_missing_item(self):
        self.as_customer()
        self.assertEqual(self.post("/add_to_cart", {"quantity": "1"}).location, "/")

    def test_add_to_cart_treats_blank_quantity_as_one(self):
        self.as_customer()
        with patch("app.add_item_to_cart") as add:
            self.post("/add_to_cart", {"item_id": "7", "quantity": "0", "restaurant_id": "2"})
        add.assert_called_once_with(42, 7, 1)

    def test_add_to_cart_other_restaurant_message(self):
        self.as_customer()
        with patch("app.add_item_to_cart", side_effect=application.DifferentRestaurantError):
            response = self.post("/add_to_cart", {"item_id": "7", "restaurant_id": "2"})
        self.assertEqual(response.location, "/restaurants/2/menu?cart=other_restaurant")

    def test_add_to_cart_other_restaurant_without_restaurant_id(self):
        self.as_customer()
        with patch("app.add_item_to_cart", side_effect=application.DifferentRestaurantError):
            response = self.post("/add_to_cart", {"item_id": "7"})
        self.assertEqual(response.location, "/")

    def test_add_to_cart_value_error_without_restaurant_id(self):
        self.as_customer()
        with patch("app.add_item_to_cart", side_effect=ValueError("gone")):
            response = self.post("/add_to_cart", {"item_id": "7"})
        self.assertEqual(response.location, "/")

    def test_add_to_cart_success_without_restaurant_id(self):
        self.as_customer()
        with patch("app.add_item_to_cart"):
            response = self.post("/add_to_cart", {"item_id": "7"})
        self.assertEqual(response.location, "/")

    def test_update_cart_changes_quantity_capped_at_99(self):
        self.as_customer()
        with patch("app.run_write") as write:
            response = self.post("/cart/update", {"item_id": "7", "quantity": "150"})
        write.assert_called_once()
        sql, params = write.call_args.args
        self.assertIn("UPDATE Cart", sql)
        self.assertEqual(params["quantity"], 99)
        self.assertEqual(params["user_id"], 42)
        self.assertEqual(response.location, "/cart?cart=updated")

    def test_update_cart_quantity_zero_deletes_row(self):
        self.as_customer()
        with patch("app.run_write") as write:
            response = self.post("/cart/update", {"item_id": "7", "quantity": "0"})
        self.assertIn("DELETE FROM Cart", write.call_args.args[0])
        self.assertEqual(response.location, "/cart?cart=updated")

    def test_update_cart_rejects_invalid_input(self):
        self.as_customer()
        with patch("app.run_write") as write:
            self.assertEqual(self.post("/cart/update", {"quantity": "2"}).location, "/cart?cart=error")
            self.assertEqual(
                self.post("/cart/update", {"item_id": "7", "quantity": "-1"}).location,
                "/cart?cart=error",
            )
        write.assert_not_called()

    def test_update_cart_database_failure(self):
        self.as_customer()
        with patch("app.run_write", side_effect=oracledb.DatabaseError("x")):
            response = self.post("/cart/update", {"item_id": "7", "quantity": "2"})
        self.assertEqual(response.location, "/cart?cart=error")

    def test_remove_from_cart(self):
        self.as_customer()
        with patch("app.run_write") as write:
            response = self.post("/cart/remove", {"item_id": "7"})
        sql, params = write.call_args.args
        self.assertIn("DELETE FROM Cart", sql)
        self.assertEqual(params["user_id"], 42)
        self.assertEqual(params["item_id"], 7)
        self.assertEqual(response.location, "/cart?cart=removed")

    def test_remove_from_cart_requires_item_id(self):
        self.as_customer()
        with patch("app.run_write") as write:
            self.assertEqual(self.post("/cart/remove").location, "/cart?cart=error")
        write.assert_not_called()

    def test_remove_from_cart_database_failure(self):
        self.as_customer()
        with patch("app.run_write", side_effect=oracledb.DatabaseError("x")):
            self.assertEqual(self.post("/cart/remove", {"item_id": "7"}).location, "/cart?cart=error")

    def test_checkout_empty_cart(self):
        self.as_customer()
        with patch("app.place_order", return_value=None):
            self.assertEqual(self.post("/checkout").location, "/cart?checkout=empty")

    def test_checkout_database_failure(self):
        self.as_customer()
        with patch("app.place_order", side_effect=oracledb.DatabaseError("x")):
            self.assertEqual(self.post("/checkout").location, "/cart?checkout=error")

    def test_checkout_success_goes_to_order(self):
        self.as_customer()
        with patch("app.place_order", return_value=15):
            self.assertEqual(self.post("/checkout").location, "/orders/15?placed=1")


class CartLogicTests(FeatureTests):
    def test_add_item_to_cart_inserts_new_row(self):
        self.cursor.fetchone.side_effect = [(2,), None]
        application.add_item_to_cart(42, 7, 2)
        self.cursor.execute.assert_any_call(
            "INSERT INTO Cart (user_id, item_id, quantity) VALUES (:1, :2, :3)",
            [42, 7, 2],
        )
        self.connection.return_value.commit.assert_called()

    def test_add_item_to_cart_increments_existing_row(self):
        self.cursor.fetchone.side_effect = [(2,), None]
        self.cursor.execute.side_effect = [
            None, None, oracledb.IntegrityError("dup"), None,
        ]
        application.add_item_to_cart(42, 7, 1)
        update_sql = self.cursor.execute.call_args.args[0]
        self.assertIn("quantity = quantity +", update_sql)

    def test_add_item_to_cart_unknown_item(self):
        self.cursor.fetchone.return_value = None
        with self.assertRaises(ValueError):
            application.add_item_to_cart(42, 99, 1)

    def test_add_item_to_cart_blocks_other_restaurant(self):
        self.cursor.fetchone.side_effect = [(2,), (1,)]
        with self.assertRaises(application.DifferentRestaurantError):
            application.add_item_to_cart(42, 7, 1)

    def test_place_order_returns_none_when_empty(self):
        self.cursor.fetchall.return_value = []
        self.assertIsNone(application.place_order(42))

    def test_place_order_rejects_mixed_restaurants(self):
        self.cursor.fetchall.return_value = [
            (1, 1, Decimal("9.99"), 1),
            (2, 1, Decimal("12.99"), 2),
        ]
        with self.assertRaises(ValueError):
            application.place_order(42)
        self.connection.return_value.rollback.assert_called()

    def test_place_order_creates_order_and_clears_cart(self):
        self.cursor.fetchall.return_value = [(7, 2, Decimal("10.00"), 2)]
        new_id = MagicMock()
        new_id.getvalue.return_value = [15]
        self.cursor.var.return_value = new_id
        self.assertEqual(application.place_order(42), 15)
        executed = [call.args[0] for call in self.cursor.execute.call_args_list if call.args]
        self.assertTrue(any("INSERT INTO Orders" in sql for sql in executed if isinstance(sql, str)))
        self.assertTrue(any("DELETE FROM Cart" in sql for sql in executed if isinstance(sql, str)))
        self.cursor.executemany.assert_called()
        self.connection.return_value.commit.assert_called()


class OrderFeatureTests(FeatureTests):
    def test_orders_require_login(self):
        self.assertEqual(self.client.get("/orders").location, "/login")
        self.assertEqual(self.client.get("/orders/1").location, "/login")

    def test_order_history_only_loads_current_user(self):
        self.as_customer()
        self.query.side_effect = [
            [CUSTOMER],
            [(9, CREATED, "Burger Joint", Decimal("9.99"), "Pending", 1)],
        ]
        response = self.client.get("/orders")
        self.assertIn(b"Burger Joint", response.data)
        sql, params = self.query.call_args.args
        self.assertIn("o.user_id = :user_id", sql)
        self.assertEqual(params["user_id"], 42)

    def test_order_history_empty(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], []]
        response = self.client.get("/orders")
        self.assertIn(b"placed any orders yet", response.data)

    def test_order_history_database_failure(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], oracledb.DatabaseError("x")]
        self.assertEqual(self.client.get("/orders").status_code, 503)

    def test_order_details_shows_lines_and_total(self):
        self.as_customer()
        self.query.side_effect = [
            [CUSTOMER],
            [(9, CREATED, "Burger Joint", "123 Main St", Decimal("19.98"), "Pending")],
            [("Cheeseburger", 2, Decimal("9.99"))],
            [],
        ]
        response = self.client.get("/orders/9")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Cheeseburger", response.data)
        self.assertIn(b"19.98", response.data)
        self.assertNotIn(b"Save review", response.data)
        self.assertIn(b"marks this order as completed", response.data)

    def test_order_details_shows_review_form_when_completed(self):
        self.as_customer()
        self.query.side_effect = [
            [CUSTOMER],
            [(9, CREATED, "Burger Joint", "123 Main St", Decimal("9.99"), "Completed")],
            [("Cheeseburger", 1, Decimal("9.99"))],
            [],
        ]
        response = self.client.get("/orders/9")
        self.assertIn(b"Save review", response.data)
        self.assertNotIn(b"marks this order as completed", response.data)

    def test_order_details_someone_elses_order_is_404(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], []]
        self.assertEqual(self.client.get("/orders/9").status_code, 404)

    def test_order_details_database_failure(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], oracledb.DatabaseError("x")]
        self.assertEqual(self.client.get("/orders/9").status_code, 503)

    def test_order_details_shows_existing_review(self):
        self.as_customer()
        self.query.side_effect = [
            [CUSTOMER],
            [(9, CREATED, "Burger Joint", "123 Main St", Decimal("9.99"), "Completed")],
            [("Cheeseburger", 1, Decimal("9.99"))],
            [(3, 5, "Great burger")],
        ]
        response = self.client.get("/orders/9")
        self.assertIn(b"Great burger", response.data)
        self.assertIn(b"Delete review", response.data)
        self.assertNotIn(b"Save review", response.data)


class ReviewFeatureTests(FeatureTests):
    def test_create_review_integrity_error_when_duplicate(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], [("Completed",)]]
        with patch("app.run_write", side_effect=oracledb.IntegrityError("uq")):
            response = self.post("/orders/9/review", {"rating": "5", "comments": "Again"})
        self.assertEqual(response.location, "/orders/9?review=exists")

    def test_create_review_database_failure(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], [("Completed",)]]
        with patch("app.run_write", side_effect=oracledb.DatabaseError("x")):
            response = self.post("/orders/9/review", {"rating": "5"})
        self.assertEqual(response.location, "/orders/9?review=error")

    def test_create_review_trims_and_allows_blank_comment(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], [("Completed",)]]
        with patch("app.run_write") as write:
            self.post("/orders/9/review", {"rating": "1", "comments": "   "})
        self.assertIsNone(write.call_args.args[1]["comments"])

    def test_create_review_rejects_rating_zero(self):
        self.as_customer()
        with patch("app.run_write") as write:
            response = self.post("/orders/9/review", {"rating": "0"})
        write.assert_not_called()
        self.assertEqual(response.location, "/orders/9?review=invalid")

    def test_create_review_rejects_preparing_orders(self):
        self.as_customer()
        self.query.side_effect = [[CUSTOMER], [("Preparing",)]]
        with patch("app.run_write") as write:
            response = self.post("/orders/9/review", {"rating": "5"})
        write.assert_not_called()
        self.assertEqual(response.location, "/orders/9?review=not_ready")

    def test_delete_review_requires_review_id(self):
        self.as_customer()
        with patch("app.run_write") as write:
            response = self.post("/orders/9/review/delete")
        write.assert_not_called()
        self.assertEqual(response.location, "/orders/9?review=error")

    def test_delete_review_database_failure(self):
        self.as_customer()
        with patch("app.run_write", side_effect=oracledb.DatabaseError("x")):
            response = self.post("/orders/9/review/delete", {"review_id": "3"})
        self.assertEqual(response.location, "/orders/9?review=error")


class KitchenFeatureTests(FeatureTests):
    def test_kitchen_invalid_view_defaults_to_active(self):
        self.as_staff()
        self.query.side_effect = [[STAFF], [], []]
        response = self.client.get("/kitchen?view=nope")
        self.assertEqual(response.status_code, 200)
        sql = self.query.call_args_list[1].args[0]
        self.assertIn("o.status <> 'Completed'", sql)

    def test_kitchen_completed_view_orders_desc(self):
        self.as_staff()
        self.query.side_effect = [[STAFF], [], []]
        self.client.get("/kitchen?view=completed")
        sql = self.query.call_args_list[1].args[0]
        self.assertIn("o.status = 'Completed'", sql)
        self.assertIn("DESC", sql)

    def test_kitchen_database_failure(self):
        self.as_staff()
        self.query.side_effect = [[STAFF], oracledb.DatabaseError("secret")]
        response = self.client.get("/kitchen")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"secret", response.data)

    def test_status_update_database_failure(self):
        self.as_staff()
        self.cursor.execute.side_effect = oracledb.DatabaseError("x")
        self.assertEqual(self.post("/kitchen/7/status", {"status": "Ready"}).status_code, 503)

    def test_kitchen_empty_state(self):
        self.as_staff()
        self.query.side_effect = [[STAFF], [], []]
        response = self.client.get("/kitchen")
        self.assertIn(b"No active orders", response.data)


class StaffMenuFeatureTests(FeatureTests):
    def test_manage_menu_unknown_restaurant_is_404(self):
        self.as_staff()
        self.query.side_effect = [[STAFF], []]
        self.assertEqual(self.client.get("/kitchen/menu").status_code, 404)

    def test_manage_menu_database_failure(self):
        self.as_staff()
        self.query.side_effect = [[STAFF], oracledb.DatabaseError("x")]
        self.assertEqual(self.client.get("/kitchen/menu").status_code, 503)

    def test_manage_menu_shows_hidden_items_to_staff(self):
        self.as_staff()
        self.query.side_effect = [
            [STAFF],
            [("Pizza Palace",)],
            [(7, "Secret Pie", "Hidden", Decimal("20"), "Pizza", 0)],
        ]
        response = self.client.get("/kitchen/menu")
        self.assertIn(b"Secret Pie", response.data)
        self.assertIn(b"Hidden", response.data)
        self.assertIn("is_available", self.query.call_args.args[0])
        self.assertNotIn("is_available = 1", self.query.call_args.args[0])

    def test_add_menu_item_requires_name_and_positive_price(self):
        self.as_staff()
        with patch("app.run_write") as write:
            self.assertIn("menu=invalid", self.post("/kitchen/menu", {"name": "", "price": "4"}).location)
            self.assertIn("menu=invalid", self.post("/kitchen/menu", {"name": "Soup", "price": "0"}).location)
            self.assertIn("menu=invalid", self.post("/kitchen/menu", {"name": "Soup", "price": "abc"}).location)
        write.assert_not_called()

    def test_add_menu_item_database_failure(self):
        self.as_staff()
        with patch("app.run_write", side_effect=oracledb.DatabaseError("x")):
            response = self.post("/kitchen/menu", {"name": "Soup", "price": "4.00"})
        self.assertEqual(response.location, "/kitchen/menu?menu=error")

    def test_update_menu_item_success(self):
        self.as_staff()
        self.cursor.rowcount = 1
        response = self.post("/kitchen/menu/7", {"price": "11.50", "description": "Updated"})
        params = self.cursor.execute.call_args.args[1]
        self.assertEqual(params["restaurant_id"], 2)
        self.assertEqual(params["price"], Decimal("11.50"))
        self.assertEqual(params["description"], "Updated")
        self.assertEqual(response.location, "/kitchen/menu?menu=updated")

    def test_update_menu_item_invalid_price(self):
        self.as_staff()
        self.assertIn("menu=invalid", self.post("/kitchen/menu/7", {"price": "-1"}).location)
        self.cursor.execute.assert_not_called()

    def test_update_menu_item_database_failure(self):
        self.as_staff()
        self.cursor.execute.side_effect = oracledb.DatabaseError("x")
        self.assertEqual(self.post("/kitchen/menu/7", {"price": "3.00"}).status_code, 503)

    def test_toggle_visibility_database_failure(self):
        self.as_staff()
        self.cursor.execute.side_effect = oracledb.DatabaseError("x")
        self.assertEqual(self.post("/kitchen/menu/7/visibility").status_code, 503)

    def test_parse_price_rules(self):
        self.assertEqual(application.parse_price("4.5"), Decimal("4.50"))
        self.assertIsNone(application.parse_price("0"))
        self.assertIsNone(application.parse_price("-2"))
        self.assertIsNone(application.parse_price("nope"))
        self.assertIsNone(application.parse_price("1000000"))


class HelperTests(unittest.TestCase):
    def test_account_home_by_role(self):
        self.assertEqual(application.account_home("staff"), "kitchen")
        self.assertEqual(application.account_home("customer"), "restaurants")


if __name__ == "__main__":
    unittest.main()
