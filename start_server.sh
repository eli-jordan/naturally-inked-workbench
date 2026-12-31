#!/bin/bash

cd src/ui && npm run build; cd -
uv run naturally-inked-workbench ui --port 8000 