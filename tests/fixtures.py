"""Repository fixtures shaped like real projects."""


def _model(cls, table, fields):
    cols = "\n\n".join(f'    {f}: Mapped[{t}] = mapped_column(\n        {d},\n        nullable=False\n    )' for f, t, d in fields)
    return (f"from sqlalchemy import String, Integer\nfrom sqlalchemy.orm import Mapped, mapped_column\n\n"
            f"from app.db.base import Base\n\n\nclass {cls}(Base):\n    __tablename__ = \"{table}\"\n\n"
            f"    {table[:-1]}_id: Mapped[int] = mapped_column(\n        primary_key=True,\n        autoincrement=True\n    )\n\n{cols}\n")


SMART_PROP_README = """# Smart-prop

A backend platform for managing properties, apartments, tenants, rental agreements, rent payments, and maintenance requests.
Built with Python, FastAPI, PostgreSQL, and MongoDB, with REST APIs for efficient property management.
"""

SMART_PROP_MAIN = '''from fastapi import FastAPI

app = FastAPI(
    title="Smart Property Rental & Maintenance Platform"
)


@app.get("/health")
def health_check():
    return {
        "status": "healthy"
    }
'''


def smart_prop(readme=True, routers=False) -> dict[str, str]:
    """The real Smart-prop layout (rupa branch): README, a /health-only entry point and 13 SQLAlchemy models."""
    files = {
        "app/main.py": SMART_PROP_MAIN,
        "app/db/base.py": "from sqlalchemy.orm import DeclarativeBase\n\n\nclass Base(DeclarativeBase):\n    pass\n",
        "app/db/database.py": "from sqlalchemy import create_engine\nfrom sqlalchemy.orm import sessionmaker\n\n"
                              "engine = create_engine('postgresql://localhost/smartprop')\nSessionLocal = sessionmaker(bind=engine)\n",
        "app/services/__init__.py": "",
        "requirements.txt": "fastapi\nuvicorn\nsqlalchemy\npsycopg2-binary\npymongo\n",
        "app/models/sla_policy.py": _model("SLAPolicy", "sla_policies", [
            ("priority", "str", "String(30)"), ("response_target", "int", "Integer"), ("resolution_target", "int", "Integer")]),
        "app/models/property.py": _model("Property", "properties", [
            ("name", "str", "String(150)"), ("address", "str", "String(255)"), ("owner_reference", "str", "String(100)")]),
        "app/models/apartment.py": _model("Apartment", "apartments", [("unit_number", "str", "String(20)"), ("rent_amount", "int", "Integer")]),
        "app/models/tenant.py": _model("Tenant", "tenants", [("full_name", "str", "String(150)"), ("email", "str", "String(255)")]),
        "app/models/user.py": _model("User", "users", [("username", "str", "String(80)"), ("password_hash", "str", "String(255)")]),
        "app/models/role.py": _model("Role", "roles", [("role_name", "str", "String(50)")]),
        "app/models/technician.py": _model("Technician", "technicians", [("full_name", "str", "String(150)"), ("skill", "str", "String(80)")]),
        "app/models/rental_agreement.py": _model("RentalAgreement", "rental_agreements", [("monthly_rent", "int", "Integer")]),
        "app/models/rent_obligation.py": _model("RentObligation", "rent_obligations", [("amount_due", "int", "Integer")]),
        "app/models/payment.py": _model("Payment", "payments", [("amount", "int", "Integer"), ("method", "str", "String(30)")]),
        "app/models/maintenance_ticket.py": _model("MaintenanceTicket", "maintenance_tickets", [
            ("title", "str", "String(200)"), ("priority", "str", "String(30)")]),
        "app/models/maintenance_assignment.py": _model("MaintenanceAssignment", "maintenance_assignments", [("status", "str", "String(30)")]),
        "app/models/audit_log.py": _model("AuditLog", "audit_logs", [("action", "str", "String(100)")]),
    }
    if readme:
        files["README.md"] = SMART_PROP_README
    if routers:
        files["app/main.py"] = SMART_PROP_MAIN + "\nfrom app.routers import properties, tickets\n\napp.include_router(properties.router)\napp.include_router(tickets.router)\n"
        files["app/routers/properties.py"] = ('from fastapi import APIRouter\n\nrouter = APIRouter(prefix="/properties")\n\n\n'
                                              '@router.get("/")\ndef list_properties():\n    return []\n\n\n'
                                              '@router.post("/")\ndef create_property():\n    return {}\n')
        files["app/routers/tickets.py"] = ('from fastapi import APIRouter\n\nrouter = APIRouter(prefix="/tickets")\n\n\n'
                                           '@router.post("/")\ndef open_ticket():\n    """A tenant reports a maintenance problem."""\n    return {}\n')
    return files


EXPRESS_APP = {
    "package.json": '{\n  "name": "shopfront",\n  "description": "Online store API for small bakeries",\n  "main": "server.js",\n'
                    '  "dependencies": {"express": "^4.19.0", "mongoose": "^8.0.0"}\n}\n',
    "server.js": "const express = require('express');\nconst orders = require('./routes/orders');\nconst app = express();\n"
                 "app.use('/api/orders', orders);\napp.listen(3000);\n",
    "routes/orders.js": "const router = require('express').Router();\nrouter.get('/', (req, res) => res.json([]));\n"
                        "router.post('/', (req, res) => res.status(201).json({}));\nmodule.exports = router;\n",
    "models/order.js": "const mongoose = require('mongoose');\nconst schema = new mongoose.Schema({ customer: String, total: Number });\n"
                       "const Order = mongoose.model('Order', schema);\nmodule.exports = Order;\n",
    "models/customer.js": "const mongoose = require('mongoose');\nconst Customer = mongoose.model('Customer', new mongoose.Schema({ name: String }));\n"
                          "module.exports = Customer;\n",
}

DJANGO_APP = {
    "manage.py": "#!/usr/bin/env python\nimport os, sys\n\nif __name__ == '__main__':\n    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'clinic.settings')\n",
    "clinic/urls.py": "from django.urls import path\nfrom appointments import views\n\nurlpatterns = [\n"
                      "    path('appointments/', views.list_appointments),\n    path('patients/<int:pk>/', views.patient_detail),\n]\n",
    "appointments/models.py": "from django.db import models\n\n\nclass Patient(models.Model):\n    name = models.CharField(max_length=100)\n\n\n"
                              "class Appointment(models.Model):\n    patient = models.ForeignKey(Patient, on_delete=models.CASCADE)\n    when = models.DateTimeField()\n",
    "appointments/views.py": "def list_appointments(request):\n    pass\n\n\ndef patient_detail(request, pk):\n    pass\n",
}

LIBRARY = {
    "README.md": "# tinyretry\n\nRetry decorator for flaky network calls.\n\n## Usage\n\n```python\n@retry(times=3)\ndef fetch(): ...\n```\n",
    "pyproject.toml": '[project]\nname = "tinyretry"\ndescription = "Retry decorator for flaky network calls"\n',
    "tinyretry/__init__.py": "from .core import retry\n",
    "tinyretry/core.py": "import time\n\n\ndef retry(times=3, delay=0.1):\n    def wrap(fn):\n        def inner(*a, **k):\n"
                         "            for i in range(times):\n                try:\n                    return fn(*a, **k)\n"
                         "                except Exception:\n                    time.sleep(delay)\n            return fn(*a, **k)\n"
                         "        return inner\n    return wrap\n",
}

README_ONLY = {
    "README.md": "# Hikebook\n\nA trail journal for hiking clubs.\n\n## Who is it for\n\nClub organisers who plan group hikes and members who log them.\n",
}
