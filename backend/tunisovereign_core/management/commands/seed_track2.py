from django.core.management.base import BaseCommand

from tunisovereign_core.seed import seed_demo_data


class Command(BaseCommand):
    help = "Seed Track 2 demo data: 5 users (4 roles), PCT depot + hospitals, cold-chain nodes, GS1 batches."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="ChangeMe123!")

    def handle(self, *args, **opts):
        users = seed_demo_data(opts["password"])
        self.stdout.write(self.style.SUCCESS(
            f"Seeded. Users: {', '.join(users)} (password: {opts['password']})"))
