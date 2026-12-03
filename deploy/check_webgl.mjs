import {createRequire} from 'node:module';
import path from 'node:path';
const require = createRequire(path.join(process.argv[2], 'package.json'));
const {chromium} = require('playwright');
const browser = await chromium.launch({headless: true,
  args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader']});
try {
  const page = await browser.newPage();
  const renderer = await page.evaluate(() => {
    const gl = document.createElement('canvas').getContext('webgl2');
    if (!gl) throw new Error('WebGL2 unavailable');
    return gl.getParameter(gl.RENDERER);
  });
  console.log(`WebGL2 ready: ${renderer}`);
} finally {
  await browser.close();
}
