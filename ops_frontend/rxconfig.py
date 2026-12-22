import reflex as rx


config = rx.Config(
    app_name="ops_frontend",
    plugins=[
        rx.plugins.RadixThemesPlugin(),
        rx.plugins.SitemapPlugin(),
    ],
)
