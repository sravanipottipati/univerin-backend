web: python manage.py migrate && python manage.py createcachetable && python collect_static_manual.py && gunicorn univerin_backend.wsgi --workers ${WEB_CONCURRENCY:-3} --threads ${GUNICORN_THREADS:-4} --worker-class gthread --timeout 60 --graceful-timeout 30 --keep-alive 5 --max-requests 1000 --max-requests-jitter 100 --log-file -
worker: python manage.py run_delivery_offer_worker
