# app/Dockerfile - the TENANT'S app image (Part 6B demo payload).
#
# This is deliberately NOT part of cloudctl: a real cloud gives you compute,
# storage and networking, and YOU bring your application image. Build once:
#
#     docker build -t mini-cloud/login-app app/
#
# then let the platform run it:  python cloudctl.py provision app.yaml
#
# Why an image build at all? No stock image ships Flask + a postgres driver.
# Baking them in at BUILD time (instead of 'pip install' at every container
# start) means starts are instant and offline - which also keeps the heal
# loop's restarts fast.
FROM python:3.12-alpine

# --no-cache-dir keeps the image small; psycopg[binary] bundles the postgres
# client library so nothing needs compiling.
RUN pip install --no-cache-dir flask "psycopg[binary]"

COPY app.py /srv/app.py

CMD ["python", "/srv/app.py"]
