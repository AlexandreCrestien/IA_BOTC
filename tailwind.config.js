/** @type {import('tailwindcss').Config} */
module.exports = {
    content: [
        "./static/**/*.html",
        "./static/js/**/*.js",
    ],
    theme: {
        extend: {
            borderColor: {
                DEFAULT: 'color-mix(in oklab, var(--border) 70%, transparent)'
            }
        }
    },
    plugins: [],
};
