#!/bin/sh
# Installs the pre-commit secret-key check (rule 16).
cd "$(git rev-parse --show-toplevel)" || exit 1
printf '#!/bin/sh\nexec python3 scripts/secret_check.py\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
echo "pre-commit secret check installed"
