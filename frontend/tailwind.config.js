/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: 'class',
  content: [
    './**/*.html',
    './js/**/*.js',
    './components/**/*.js',
    '!./node_modules/**',
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', '-apple-system', 'BlinkMacSystemFont', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'monospace'],
      },
      colors: {
        surface: {
          DEFAULT: '#10131a',
          dim: '#090b0f',
          container: '#151922',
          card: '#191e29',
          border: 'rgba(255, 255, 255, 0.08)',
          hover: '#1c212c',
        },
        accent: {
          DEFAULT: '#10b981',
          hover: '#059669',
          subtle: '#064e3b',
        },
      },
    },
  },
  plugins: [],
};
