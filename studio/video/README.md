# AdMuse Video Studio

Use Studio to preview a canvas and replace individual shots. From the repository root, with Python 3.12+ and Node.js installed, run the following commands.

```sh
python -m pip install ./admuse-video -r studio/video/requirements.txt
npm ci --prefix admuse-video/node
npm ci --prefix studio/video/frontend
npm run build --prefix studio/video/frontend
cd studio/video
python -m server --workspace ./workspace
```

Open [Studio](http://127.0.0.1:8877). See the [first-start guide](../../admuse-video/docs/first-start.md) for local rendering tools and model services.
