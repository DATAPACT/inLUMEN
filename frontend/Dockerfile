FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400

# Set working directory
WORKDIR /app

# Copy package files and install dependencies
COPY package*.json ./
RUN npm ci

# Copy the rest of the frontend
COPY . .

# Expose the same port your Vite app uses
EXPOSE 8080

# Run the development server, binding to all interfaces
CMD ["npm", "run", "dev", "--", "--host"]
