from pathlib import Path

from sqlalchemy import text
from sqlmodel import select

from app import main, models, security
from app.migrate import MigrationRunner
from pg_client_mixin import PgClientTestCase


STYLES = ["On The Rock", "Soda", "Water"]


class TestMorinagaDrinkStyles(PgClientTestCase):
    def test_drink_styles_on_qr_and_pos(self):
        if self.session.get(models.Tenant, 3):
            self.skipTest("Local fixtures already occupy the launch ID")
        tenant = models.Tenant(id=3, name="Morinaga Ramen Izakaya", is_demo=False,
                               lunch_specials_enabled=True, force_lunch=True)
        self.session.add_all([tenant, models.Tenant(id=4, name="Other restaurant")])
        self.session.flush()
        owner = models.User(tenant_id=3, email="drink-qa@sakorio.sg", hashed_password="unused",
                            full_name="Drink QA", role=models.UserRole.owner)
        table = models.Table(tenant_id=3, name="QA", is_active=True)
        self.session.add_all([owner, table])

        def drink(name, section, tenant_id=3):
            product = models.Product(tenant_id=tenant_id, name=name, category="Drinks",
                                     subcategory=section, price_cents=1000)
            self.session.add(product)
            self.session.flush()
            return product

        shochu = drink("DAIYAME", "Shochu")
        wine = drink("Yuzu Wine", "Fruit Liquor & Wine")
        others = [drink("Mogamigawa", "Sake"), drink("Kaku Highball", "Whisky"),
                  drink("Umeshu", "Plum Wine"), drink("White", "Wines")]
        excluded = [drink("Asahi", "Beer"), drink("Calpis Sour", "Shochu Cocktail"),
                    drink("Calpis", "Soft Drinks"), drink("Other sake", "Sake", 4)]
        bottle = "Bottle (900 ml)"
        serving = models.ProductQuestion(tenant_id=3, product_id=shochu.id, label="Serving",
            type=models.ProductQuestionType.choice, required=True,
            options={"choices": ["Glass", bottle], "prices_cents": {bottle: 10000}})
        old = models.ProductQuestion(tenant_id=3, product_id=wine.id, label="Serving",
            type=models.ProductQuestionType.choice, options=["On the Rocks", "With Soda"])
        self.session.add_all([serving, old])
        self.session.commit()
        path = Path(__file__).resolve().parents[1] / "migrations"
        sql = (path / "20261217220000_morinaga_drink_serving_style.sql").read_text(encoding="utf-8")
        for _ in range(2):
            for stmt in MigrationRunner(path)._split_sql_statements(sql):
                self.session.execute(text(stmt))
            self.session.commit()

        assert not self.session.exec(select(models.ProductQuestion).where(
            models.ProductQuestion.product_id.in_([p.id for p in excluded]))).all()
        headers = {"Authorization": "Bearer " + security.create_access_token({
            "sub": owner.email, "tenant_id": 3, "token_version": owner.token_version})}
        menu = f"/menu/{table.token}"
        qr = main._sign_public_table_qr_access(table.token)
        for lunch in (True, False):
            tenant.lunch_specials_enabled = tenant.force_lunch = lunch
            self.session.commit()
            for rows in (self.client.get(menu, params={"qr_access": qr}).json()["products"],
                         self.client.get("/products", headers=headers).json()):
                questions = {p["id"]: p["questions"] for p in rows}
                assert questions[wine.id][0]["id"] == old.id
                for product in [wine, *others]:
                    assert len(questions[product.id]) == 1
                portion, style = questions[shochu.id]
                assert portion["id"] == serving.id
                assert portion["options"]["prices_cents"][bottle] == (10220 if lunch else 10000)
                for product in [wine, shochu, *others]:
                    q = questions[product.id][-1]
                    assert q["required"] and not q["multi"]
                    assert q["options"]["choices"] == STYLES

            def submit(choice, size="Glass"):
                answers = {str(serving.id): size}
                if choice is not None:
                    answers[str(style["id"])] = choice
                item = {"product_id": shochu.id, "quantity": 1, "source": "product",
                        "customization_answers": answers, "expected_base_price_cents": 780 if lunch else 1000}
                if lunch:
                    return self.client.post(menu + "/order", json={"qr_access": qr, "items": [item]})
                return self.client.post("/orders/staff", headers=headers, json={"table_id": table.id, "items": [item]})

            for bad in (None, "Neat", ["Water", "Soda"]):
                assert submit(bad).status_code == 422
                self.session.rollback()
            for choice in STYLES:
                response = submit(choice)
                assert response.status_code == 200, response.text
            assert submit("Water", bottle).status_code == 200

        items = self.session.exec(select(models.OrderItem).where(models.OrderItem.product_id == shochu.id)).all()
        assert sorted(i.price_cents for i in items for _ in range(i.quantity)) == [780]*3 + [1000]*3 + [11000]*2
        assert {i.customization_summary for i in items} == {
            *(f"Serving: Glass · Serving style: {choice}" for choice in STYLES),
            f"Serving: {bottle} · Serving style: Water",
        }
