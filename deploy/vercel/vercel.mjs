const configured = process.env.MAREA_ORIGIN?.trim();
if (!configured) throw new Error('Define MAREA_ORIGIN con la URL HTTPS del servidor Docker.');
const backend = new URL(configured);
if (backend.protocol !== 'https:' || backend.pathname !== '/' ||
    backend.username || backend.password || backend.search || backend.hash) {
  throw new Error('MAREA_ORIGIN debe ser un origen HTTPS sin credenciales ni rutas.');
}

export const config = {
  framework: null,
  outputDirectory: 'public',
  rewrites: [
    { source: '/', destination: backend.origin + '/' },
    { source: '/:path*', destination: backend.origin + '/:path*' },
  ],
};

